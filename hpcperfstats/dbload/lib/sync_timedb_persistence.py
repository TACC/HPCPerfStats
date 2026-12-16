"""
Versioned persistence contract for sync_timedb operator sidecars.

Attributes:
  DEAD_LETTER_SCHEMA_VERSION: Attribute.
  FILE_COMPLETE_INGEST_MARK_SCHEMA_VERSION: Attribute.
  INGEST_CHECKPOINT_SCHEMA_VERSION: Attribute.
  JOB_STORE_SNAPSHOT_SCHEMA_VERSION: Job-store sidecar schema version.
  LEGACY_ORPHAN_ARTIFACT_PATHS: Attribute.
  LogFn: Attribute.
  MAINT_HINTS_SCHEMA_VERSION: Attribute.
  MANIFEST_SCHEMA_VERSION: Attribute.
  QUEUE_DEAD_LETTER_SCHEMA_VERSION: Attribute.
  SEALED_MEMBER_MAP_SCHEMA_VERSION: Schema of the per-day sealed member map
    written beside the daily ``.tar.zst`` (``sealed_member_map`` kind).
  LATE_APPEND_HOLD_SCHEMA_VERSION: Schema of the late-segment hold sidecar
    (``late_append_hold`` kind: ``entries`` day -> first pending time).
  PERSISTENCE_ARTIFACT_REGISTRY: Attribute.
  PERSISTENCE_CONTRACT_BASENAME: Attribute.
  SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION: Attribute.
  UNPARSABLE_RAW_SCHEMA_VERSION: Attribute.
  ZERO_HOST_INGEST_MARK_SCHEMA_VERSION: Attribute.
  _DICT_ENTRIES_KINDS: Fingerprint-mark kinds whose ``entries`` value is a dict.
  _DICT_PASSTHROUGH_KINDS: Kinds unwrapped as the raw dict envelope.
  _KIND_LOAD_DEFAULT_FACTORY: Per-kind default payload constructors.
  _KIND_SCHEMA_VERSION: Mapping of persistence kind to schema version.
  _LIST_ENTRY_KINDS: List-shaped kinds stored under envelope ``entries``.
  _MANIFEST_KINDS: Day-close / day-raw manifest kinds.
  PersistenceContractMismatchError: Raised when allow_reset=False and
    on-disk contract_version disagrees.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from collections.abc import Callable
from typing import Any

from hpcperfstats.dbload.lib.print_utils import ingest_logging

# Bump when ANY persisted semantics change (day-close eligibility, checkpoint
# shape, manifest phase meaning, delete-gate assumptions, hints debt, etc.).
SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION = 9

PERSISTENCE_CONTRACT_BASENAME = ".sync_timedb_persistence.json"

# Orphan sidecars removed from registry at v6; still deleted on contract reset.
LEGACY_ORPHAN_ARTIFACT_PATHS: tuple[str, ...] = (
  ".sync_timedb_startup_tar_seal.json",
  ".sync_timedb_startup_raw_removal.json",
)

# Canonical artifact registry (kind -> relative path under archive_data_dir).
PERSISTENCE_ARTIFACT_REGISTRY: dict[str, str] = {
  "ingest_checkpoint": ".sync_timedb_state.json",
  "archive_dead_letter": ".sync_timedb_dead_letter.json",
  "queue_dead_letter": ".sync_timedb_queue_dead_letter.json",
  "archive_maint_hints": ".sync_archive_maint_hints.json",
  "day_close_manifest": ".sync_timedb_async_day_close.json",
  "day_raw_removal_dir": ".sync_timedb_day_raw_removal",
  "unparsable_raw": ".sync_timedb_unparsable_raw.json",
  "zero_host_ingest_mark": ".sync_timedb_zero_host_ingest_mark.json",
  "file_complete_ingest_mark": ".sync_timedb_file_complete_ingest_mark.json",
  "job_store_snapshot": ".sync_timedb_job_store.json",
  "archive_members_store_dir": ".sync_timedb_archive_members",
  "late_append_hold": ".sync_timedb_late_append_hold.json",
}

INGEST_CHECKPOINT_SCHEMA_VERSION = 1
MANIFEST_SCHEMA_VERSION = 1
MAINT_HINTS_SCHEMA_VERSION = 2
UNPARSABLE_RAW_SCHEMA_VERSION = 1
DEAD_LETTER_SCHEMA_VERSION = 1
QUEUE_DEAD_LETTER_SCHEMA_VERSION = 1
ZERO_HOST_INGEST_MARK_SCHEMA_VERSION = 1
FILE_COMPLETE_INGEST_MARK_SCHEMA_VERSION = 1
JOB_STORE_SNAPSHOT_SCHEMA_VERSION = 1
SEALED_MEMBER_MAP_SCHEMA_VERSION = 1
LATE_APPEND_HOLD_SCHEMA_VERSION = 1

LogFn = Callable[..., Any] | None

_KIND_SCHEMA_VERSION: dict[str, int] = {
  "ingest_checkpoint": INGEST_CHECKPOINT_SCHEMA_VERSION,
  "archive_dead_letter": DEAD_LETTER_SCHEMA_VERSION,
  "queue_dead_letter": QUEUE_DEAD_LETTER_SCHEMA_VERSION,
  "unparsable_raw": UNPARSABLE_RAW_SCHEMA_VERSION,
  "archive_maint_hints": MAINT_HINTS_SCHEMA_VERSION,
  "day_close_manifest": MANIFEST_SCHEMA_VERSION,
  "day_raw_removal": MANIFEST_SCHEMA_VERSION,
  "zero_host_ingest_mark": ZERO_HOST_INGEST_MARK_SCHEMA_VERSION,
  "file_complete_ingest_mark": FILE_COMPLETE_INGEST_MARK_SCHEMA_VERSION,
  "job_store_snapshot": JOB_STORE_SNAPSHOT_SCHEMA_VERSION,
  "sealed_member_map": SEALED_MEMBER_MAP_SCHEMA_VERSION,
  "late_append_hold": LATE_APPEND_HOLD_SCHEMA_VERSION,
}
_LIST_ENTRY_KINDS = frozenset(
  {
    "ingest_checkpoint",
    "archive_dead_letter",
    "queue_dead_letter",
    "unparsable_raw",
  }
)
_MANIFEST_KINDS = frozenset(
  {
    "day_close_manifest",
    "day_raw_removal",
  }
)
_DICT_ENTRIES_KINDS = frozenset(
  {
    "zero_host_ingest_mark",
    "file_complete_ingest_mark",
    "sealed_member_map",
    "late_append_hold",
  }
)
_DICT_PASSTHROUGH_KINDS = frozenset(
  {
    "archive_maint_hints",
    "day_close_manifest",
    "day_raw_removal",
    "zero_host_ingest_mark",
    "file_complete_ingest_mark",
    "sealed_member_map",
    "late_append_hold",
  }
)
_KIND_LOAD_DEFAULT_FACTORY: dict[str, Callable[[], Any]] = {
  "ingest_checkpoint": list,
  "archive_dead_letter": list,
  "queue_dead_letter": list,
  "unparsable_raw": list,
  "archive_maint_hints": lambda: None,
  "day_close_manifest": lambda: None,
  "day_raw_removal": lambda: None,
  "zero_host_ingest_mark": lambda: {"entries": {}},
  "file_complete_ingest_mark": lambda: {"entries": {}},
  "sealed_member_map": lambda: None,
  "late_append_hold": lambda: {"entries": {}},
  "job_store_snapshot": lambda: {
    "ingest": {},
    "lists": {},
    "pending": {},
    "payloads": {},
    "last_append": {},
  },
}


def persistence_contract_path(archive_data_dir: str) -> str:
  """
  Persistence contract path.

  Args:
    archive_data_dir (str): String for archive data dir.

  Returns:
    str: str produced by this call.

  Examples:
    >>> persistence_contract_path("x")  # doctest: +SKIP
  """
  return os.path.join(archive_data_dir, PERSISTENCE_CONTRACT_BASENAME)


def artifact_path(archive_data_dir: str, kind: str) -> str:
  """
  Artifact path.

  Args:
    archive_data_dir (str): String for archive data dir.
    kind (str): String for kind.

  Returns:
    str: str produced by this call.

  Raises:
    KeyError: Raised when ``artifact_path`` hits a ``KeyError`` failure path.

  Examples:
    >>> artifact_path("x", "x")  # doctest: +SKIP
  """
  rel = PERSISTENCE_ARTIFACT_REGISTRY.get(kind)
  if rel is None:
    raise KeyError(f"unknown persistence artifact kind: {kind}")
  return os.path.join(archive_data_dir, rel)


def _read_json_file(path: str) -> Any:
  """
  Internal helper to read the json file.

  Args:
    path (str): String for path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _read_json_file("x")  # doctest: +SKIP
  """
  try:
    with open(path, encoding="utf-8") as handle:
      return json.load(handle)
  except OSError, ValueError, TypeError, json.JSONDecodeError:
    return None


def _save_json_atomic(
  path: str,
  payload: Any,
  *,
  compact: bool = False,
) -> None:
  """
  Internal helper to save the json atomic.

  Args:
    path (str): String for path.
    payload (Any): Value to inspect (typically a numeric scalar).
    compact (bool): Boolean flag for compact.

  Returns:
    None

  Raises:
    Exception: Raised when ``_save_json_atomic`` hits a ``Exception`` failure
    path.

  Examples:
    >>> _save_json_atomic("x", None, True)  # doctest: +SKIP
  """
  parent = os.path.dirname(str(path)) or "."
  os.makedirs(parent, exist_ok=True)
  fd, tmp_path = tempfile.mkstemp(
    prefix=".atomic.",
    suffix=os.path.basename(path),
    dir=parent,
  )
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
      if compact:
        json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
      else:
        json.dump(payload, handle)
    os.replace(tmp_path, path)
  except Exception:
    with contextlib.suppress(OSError):
      os.unlink(tmp_path)
    raise


def _unlink_path(path: str, log_fn: LogFn) -> None:
  """
  Internal helper to handle unlink path.

  Args:
    path (str): String for path.
    log_fn (LogFn): Log fn.

  Returns:
    None

  Examples:
    >>> _unlink_path("x", None)  # doctest: +SKIP
  """
  try:
    if os.path.isfile(path):
      os.remove(path)
  except OSError as exc:
    if log_fn:
      log_fn(
        f"persistence reset could not unlink {path}: {exc}",
        flush=True,
      )


def _unlink_tree(path: str, log_fn: LogFn) -> None:
  """
  Internal helper to handle unlink tree.

  Args:
    path (str): String for path.
    log_fn (LogFn): Log fn.

  Returns:
    None

  Examples:
    >>> _unlink_tree("x", None)  # doctest: +SKIP
  """
  if not os.path.isdir(path):
    _unlink_path(path, log_fn)
    return
  for root, dirs, files in os.walk(path, topdown=False):
    for name in files:
      _unlink_path(os.path.join(root, name), log_fn)
    for name in dirs:
      try:
        os.rmdir(os.path.join(root, name))
      except OSError as exc:
        if log_fn:
          log_fn(
            f"persistence reset could not rmdir {os.path.join(root, name)}: {exc}",
            flush=True,
          )
  try:
    os.rmdir(path)
  except OSError as exc:
    if log_fn:
      log_fn(
        f"persistence reset could not rmdir {path}: {exc}",
        flush=True,
      )


def reset_sync_timedb_persistence(
  archive_data_dir: str,
  *,
  log_fn: LogFn = None,
) -> None:
  """
  Delete all registered sidecar artifacts (best-effort).

  Args:
    archive_data_dir (str): String for archive data dir.
    log_fn (LogFn): Log fn.

  Returns:
    None

  Examples:
    >>> reset_sync_timedb_persistence("x", None)  # doctest: +SKIP
  """
  if not archive_data_dir:
    return
  for kind, rel in PERSISTENCE_ARTIFACT_REGISTRY.items():
    path = os.path.join(archive_data_dir, rel)
    if kind in ("day_raw_removal_dir", "archive_members_store_dir"):
      _unlink_tree(path, log_fn)
    else:
      _unlink_path(path, log_fn)
  for rel in LEGACY_ORPHAN_ARTIFACT_PATHS:
    _unlink_path(os.path.join(archive_data_dir, rel), log_fn)
  _unlink_path(persistence_contract_path(archive_data_dir), log_fn)


def _read_contract_version(archive_data_dir: str) -> int | None:
  """
  Internal helper to read the contract version.

  Args:
    archive_data_dir (str): String for archive data dir.

  Returns:
    Optional[int]: Optional[int] - the result, or None when unavailable.

  Examples:
    >>> _read_contract_version("x")  # doctest: +SKIP
  """
  raw = _read_json_file(persistence_contract_path(archive_data_dir))
  if not isinstance(raw, dict):
    return None
  version = raw.get("contract_version")
  try:
    return int(version)
  except TypeError, ValueError:
    return None


class PersistenceContractMismatchError(RuntimeError):
  """
  On-disk persistence contract_version disagrees and reset is forbidden.

  Subclasses ``RuntimeError`` so orchestrator / ``--jid`` boot fail closed
  instead of running against mixed sidecar semantics.

  Args:
    message (str): Operator-facing mismatch description.

  Attributes:
    message: Stored error text.

  Examples:
    >>> str(PersistenceContractMismatchError("old=-1 new=8"))
    'old=-1 new=8'
  """

  def __init__(self, message: str) -> None:
    """
    Store the mismatch description.

    Args:
      message (str): Operator-facing mismatch description.

    Returns:
      None

    Examples:
      >>> PersistenceContractMismatchError("x").args[0]
      'x'
    """
    super().__init__(message)


def ensure_persistence_contract(
  archive_data_dir: str,
  *,
  log_fn: LogFn = None,
  allow_reset: bool = True,
) -> bool:
  """
  Ensure on-disk contract matches current version; optionally reset sidecars.

  Args:
    archive_data_dir (str): Archive data directory.
    log_fn (LogFn): Optional logger.
    allow_reset (bool): When True (default; queue orchestrator and
      ``--jid`` boot), version mismatch resets registered sidecars and
      writes the current contract. When False, refuse wipe on mismatch
      (tests / explicit refuse). A missing contract file is initialized
      without wiping sidecars even when ``allow_reset`` is False.

  Returns:
    bool: True when a reset ran.

  Raises:
    PersistenceContractMismatchError: Version mismatch when
      ``allow_reset`` is False.

  Examples:
    >>> ensure_persistence_contract(
    ...   "/tmp/archive", allow_reset=False
    ... )  # doctest: +SKIP
  """
  with ingest_logging():
    return _ensure_persistence_contract_inner(
      archive_data_dir,
      log_fn=log_fn,
      allow_reset=allow_reset,
    )


def _ensure_persistence_contract_inner(
  archive_data_dir: str,
  *,
  log_fn: LogFn = None,
  allow_reset: bool = True,
) -> bool:
  """
  Internal helper to ensure the persistence contract inner.

  Args:
    archive_data_dir (str): Archive data directory.
    log_fn (LogFn): Optional logger.
    allow_reset (bool): When False, refuse wipe on version mismatch
      (API / tests). Production boot uses True so mismatch auto-resets.
      A missing contract file is initialized in place (no sidecar reset).

  Returns:
    bool: True when a reset ran.

  Raises:
    PersistenceContractMismatchError: Version mismatch when
      ``allow_reset`` is False.

  Examples:
    >>> _ensure_persistence_contract_inner(
    ...   "/tmp/a", allow_reset=False
    ... )  # doctest: +SKIP
  """
  if not archive_data_dir:
    return False
  os.makedirs(archive_data_dir, exist_ok=True)
  current = SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION
  on_disk = _read_contract_version(archive_data_dir)
  if on_disk == current:
    if log_fn:
      log_fn(
        f"persistence contract v{current} active",
        flush=True,
      )
    return False
  if not allow_reset:
    if on_disk is None:
      payload = {
        "contract_version": current,
        "written_at": time.time(),
      }
      _save_json_atomic(persistence_contract_path(archive_data_dir), payload)
      if log_fn:
        log_fn(
          f"persistence contract v{current} active",
          flush=True,
        )
      return False
    detail = f"persistence contract mismatch old={on_disk} new={current} (reset refused)"
    if log_fn:
      log_fn(detail, flush=True)
    raise PersistenceContractMismatchError(detail)
  reset_sync_timedb_persistence(archive_data_dir, log_fn=log_fn)
  payload = {
    "contract_version": current,
    "written_at": time.time(),
  }
  _save_json_atomic(persistence_contract_path(archive_data_dir), payload)
  if log_fn:
    log_fn(
      f"persistence reset old={on_disk if on_disk is not None else 'missing'} new={current}",
      flush=True,
    )
  return True


def _expected_schema_version(kind: str) -> int | None:
  """
  Internal helper to handle expected schema version.

  Args:
    kind (str): String for kind.

  Returns:
    Optional[int]: Optional[int] - the result, or None when unavailable.

  Examples:
    >>> _expected_schema_version("ingest_checkpoint")
    1
  """
  return _KIND_SCHEMA_VERSION.get(kind)


def _persistence_schema_version_ok(
  raw: dict,
  *,
  kind: str,
  expected: int | None,
  log_fn: LogFn = None,
  allowed: frozenset[int] | None = None,
  version_key_fallback: bool = False,
) -> bool:
  """
  Return False when a present schema_version is not an accepted integer.

  Args:
    raw (dict): Loaded JSON object for this artifact kind.
    kind (str): Persistence registry kind token.
    expected (int | None): Current schema version for ``kind``.
    log_fn (LogFn): Optional reject logger.
    allowed (frozenset[int] | None): Extra accepted integers besides
      ``expected``. ``archive_maint_hints`` passes ``frozenset({1})``.
    version_key_fallback (bool): Also read legacy ``version`` when
      ``schema_version`` is missing.

  Returns:
    bool: True when the version is absent or accepted.

  Examples:
    >>> _persistence_schema_version_ok(
    ...   {"schema_version": 1},
    ...   kind="ingest_checkpoint",
    ...   expected=1,
    ... )
    True
  """
  if expected is None:
    return True
  schema = raw.get("schema_version")
  if schema is None and version_key_fallback:
    schema = raw.get("version")
  if schema is None:
    return True
  try:
    schema_i = int(schema)
  except TypeError, ValueError:
    return False
  accepted = {expected}
  if allowed:
    accepted.update(allowed)
  if schema_i in accepted:
    return True
  if log_fn:
    if kind == "archive_maint_hints":
      log_fn(
        f"reject archive_maint_hints schema_version={schema} expected={expected}",
        flush=True,
      )
    else:
      log_fn(
        f"reject {kind} schema_version={schema} expected={expected}",
        flush=True,
      )
  return False


def _validate_envelope(raw: Any, *, kind: str, log_fn: LogFn = None) -> bool:
  """
  Return False when envelope schema/version/shape is unsupported.

  Args:
    raw (Any): Raw passed to this helper.
    kind (str): String for kind.
    log_fn (LogFn): Log fn.

  Returns:
    bool: True or False for this check.

  Examples:
    >>> _validate_envelope(None, kind="ingest_checkpoint")
    False
  """
  if raw is None:
    return False
  expected = _expected_schema_version(kind)
  if kind in _LIST_ENTRY_KINDS:
    if isinstance(raw, list):
      return True
    if not isinstance(raw, dict):
      return False
    if not _persistence_schema_version_ok(
      raw,
      kind=kind,
      expected=expected,
      log_fn=log_fn,
    ):
      return False
    return isinstance(raw.get("entries"), list)
  if kind == "archive_maint_hints":
    if not isinstance(raw, dict):
      return False
    # Legacy on-disk hints used ``version`` 1 before the persistence
    # envelope standardized on ``schema_version`` == expected.
    return _persistence_schema_version_ok(
      raw,
      kind=kind,
      expected=expected,
      log_fn=log_fn,
      allowed=frozenset({1}),
      version_key_fallback=True,
    )
  if kind in _MANIFEST_KINDS:
    if not isinstance(raw, dict):
      return False
    if not _persistence_schema_version_ok(
      raw,
      kind=kind,
      expected=expected,
      log_fn=log_fn,
      version_key_fallback=True,
    ):
      return False
    from hpcperfstats.dbload.lib.sync_timedb_manifest_contract import (
      validate_manifest_payload,
    )

    if not validate_manifest_payload(kind, raw):
      if log_fn:
        log_fn(
          f"reject {kind} manifest missing required fields",
          flush=True,
        )
      return False
    return True
  if kind in _DICT_ENTRIES_KINDS:
    if not isinstance(raw, dict):
      return False
    if not _persistence_schema_version_ok(
      raw,
      kind=kind,
      expected=expected,
      log_fn=log_fn,
    ):
      return False
    entries = raw.get("entries")
    return entries is None or isinstance(entries, dict)
  if kind == "job_store_snapshot":
    if not isinstance(raw, dict):
      return False
    if not _persistence_schema_version_ok(
      raw,
      kind=kind,
      expected=expected,
      log_fn=log_fn,
    ):
      return False
    ingest = raw.get("ingest")
    return ingest is None or isinstance(ingest, dict)
  return True


def _unwrap_envelope(raw: Any, *, kind: str) -> Any:
  """
  Internal helper to handle unwrap envelope.

  Args:
    raw (Any): Raw passed to this helper.
    kind (str): String for kind.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _unwrap_envelope(["a"], kind="ingest_checkpoint")
    ['a']
  """
  if kind in _LIST_ENTRY_KINDS:
    if isinstance(raw, list):
      return raw
    if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
      return raw["entries"]
    return None
  if kind in _DICT_PASSTHROUGH_KINDS:
    return raw if isinstance(raw, dict) else None
  if kind == "job_store_snapshot":
    if isinstance(raw, dict):
      return {
        "ingest": raw.get("ingest") or {},
        "lists": raw.get("lists") or {},
        "pending": raw.get("pending") or {},
        "payloads": raw.get("payloads") or {},
        "last_append": raw.get("last_append") or {},
      }
    return None
  return raw


def load_persistence_document(
  path: str,
  kind: str,
  *,
  default: Any = None,
  log_fn: LogFn = None,
  strict: bool = False,
) -> Any:
  """
  Load a registered artifact after ``ensure_persistence_contract``.

  A missing file returns ``default``. An existing file that cannot be read,
  parsed or validated also returns ``default``, unless ``strict`` asks to
  raise instead (a fail-closed gate must not read a broken file as empty).

  Args:
    path (str): String for path.
    kind (str): String for kind.
    default (Any): Default passed to this helper.
    log_fn (LogFn): Log fn.
    strict (bool): Raise ``ValueError`` for an existing file that does not
      load.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    ValueError: With ``strict``, when an existing file does not load.

  Examples:
    >>> load_persistence_document("x", "x", None, None)  # doctest: +SKIP
  """
  if default is None:
    factory = _KIND_LOAD_DEFAULT_FACTORY.get(kind)
    default = factory() if factory is not None else None
  if not path or not os.path.isfile(path):
    return default
  raw = _read_json_file(path)
  unwrapped = (
    _unwrap_envelope(raw, kind=kind)
    if _validate_envelope(raw, kind=kind, log_fn=log_fn)
    else None
  )
  if unwrapped is None and strict:
    raise ValueError(f"unreadable {kind} document path={path}")
  return default if unwrapped is None else unwrapped


def save_persistence_document(
  path: str,
  kind: str,
  payload: Any,
  *,
  compact: bool = True,
) -> None:
  """
  Persist a registered artifact with contract/schema envelope where needed.

  Args:
    path (str): String for path.
    kind (str): String for kind.
    payload (Any): Value to inspect (typically a numeric scalar).
    compact (bool): Boolean flag for compact.

  Returns:
    None

  Examples:
    >>> save_persistence_document("x", "x", None, True)  # doctest: +SKIP
  """
  contract_version = SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION
  schema_version = _KIND_SCHEMA_VERSION.get(kind)
  if kind in _LIST_ENTRY_KINDS:
    envelope = {
      "contract_version": contract_version,
      "schema_version": schema_version,
      "entries": list(payload or []),
    }
    _save_json_atomic(path, envelope, compact=compact)
    return
  if kind == "archive_maint_hints":
    if not isinstance(payload, dict):
      payload = {}
    payload = dict(payload)
    payload["contract_version"] = contract_version
    payload.setdefault("schema_version", MAINT_HINTS_SCHEMA_VERSION)
    payload.pop("version", None)
    _save_json_atomic(path, payload, compact=compact)
    return
  if kind in _MANIFEST_KINDS:
    if not isinstance(payload, dict):
      payload = {}
    payload = dict(payload)
    payload["contract_version"] = contract_version
    payload.setdefault("schema_version", MANIFEST_SCHEMA_VERSION)
    _save_json_atomic(path, payload, compact=compact)
    return
  if kind in _DICT_ENTRIES_KINDS:
    if not isinstance(payload, dict):
      payload = {}
    payload = dict(payload)
    payload["contract_version"] = contract_version
    payload.setdefault("schema_version", schema_version)
    if not isinstance(payload.get("entries"), dict):
      payload["entries"] = {}
    _save_json_atomic(path, payload, compact=compact)
    return
  if kind == "job_store_snapshot":
    if not isinstance(payload, dict):
      payload = {}
    envelope = {
      "contract_version": contract_version,
      "schema_version": JOB_STORE_SNAPSHOT_SCHEMA_VERSION,
      "ingest": dict(payload.get("ingest") or {}),
      "lists": dict(payload.get("lists") or {}),
      "pending": dict(payload.get("pending") or {}),
      "payloads": dict(payload.get("payloads") or {}),
      "last_append": dict(payload.get("last_append") or {}),
    }
    _save_json_atomic(path, envelope, compact=compact)
    return
  _save_json_atomic(path, payload, compact=compact)

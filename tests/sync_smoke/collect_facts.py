"""Read-only sync_timedb state facts collector, streamed into the pipeline.

The sync wrapper runs this file, after ``tests/smoke_core/collector_base.py``
(``facts_bundle sync`` in ``tests/lib/deploy_smoke_common.sh``), as one
stdin program inside the running pipeline container (it needs the
container's PID namespace and the ``hpcperfstats`` data volume)::

  facts_bundle sync | podman exec -i -u hpcperfstats <pipeline> python3 -I -

``_Collector`` and ``_skipped`` come from ``collector_base.py``, whose
docstring states the concatenation contract this file obeys.

``-I`` drops ``PYTHONPATH`` and the script directory from ``sys.path``, so
the only project code reachable is the installed ``hpcperfstats`` package,
and the module imported from it up front is ``conf_parser`` (stdlib-only,
no Django) for the archive paths and the day-close settings. Two product
checks are imported lazily and degrade to None when they fail
(``restore_failed_salvage_is_covered``, ``zstd_cli.resume_offset``).
Everything else is stdlib; the seal quiet rule is a twin of the product's pure
``sync_timedb_job_reconstruct.seal_quiet_wait_reason`` (parity test in
``test_sync_smoke_collect_facts.py``).

The collector is bounded: directory listings, ``stat`` calls and small
sidecars only. It never walks the raw stats tree; it reads a large sidecar
only up to a byte cap (over the cap the section is
``{"skipped": "<reason>"}``), and the phase=done manifest check stops at a
byte, ``stat`` and time budget. It writes nothing and signals nothing.

Output: one JSON document on stdout, shaped as ``facts_schema.json``
documents. Any section may be ``{"skipped": "<reason>"}``; per-section
failures are listed in ``errors`` and never abort the run.

Path resolution: ``--archive-dir`` / ``--daily-archive-dir``, then the
``HPC_SYNC_SMOKE_ARCHIVE_DIR`` / ``HPC_SYNC_SMOKE_DAILY_ARCHIVE_DIR``
environment variables (tests), then the ``conf_parser`` getters.

Attributes:
  SCHEMA_VERSION (int): ``schema_version`` of the emitted document.
  ENV_ARCHIVE_DIR (str): Environment override for ``archive_dir``.
  ENV_DAILY_ARCHIVE_DIR (str): Environment override for
    ``daily_archive_dir``.
  JOB_STORE_MAX_BYTES (int): Default job store byte cap.
  SIDECAR_MAX_BYTES (int): Cap for the dead-letter and integrity sidecars.
  SMALL_SIDECAR_MAX_BYTES (int): Cap for the last-exit and persistence
    contract records.
  MANIFEST_HEAD_BYTES (int): Bytes read to find a manifest's ``phase``.
  MANIFEST_FULL_PARSE_MAX_BYTES (int): Largest manifest parsed in full.
  MANIFEST_PARSE_BUDGET_BYTES (int): Total bytes of phase=done manifests
    parsed per run.
  MANIFEST_STAT_BUDGET (int): Raw-path ``stat`` calls per run.
  MANIFEST_TIME_BUDGET_S (float): Wall-clock budget of the manifest check.
  SHARD_FULL_PARSE_MAX_BYTES (int): Largest members shard parsed in full;
    larger shards are read at head and tail only.
  SHARD_PEEK_BYTES (int): Head and tail bytes read from a large shard.
  LIST_CAP (int): Longest list emitted per section (``*_truncated`` counts
    the rest).
  CMDLINE_MAX_CHARS (int): Longest command line kept per process.
  REGISTRY_SIDECARS (dict[str, str]): Sidecar kind to basename under
    ``archive_dir`` (``sync_timedb_persistence`` registry plus the
    unregistered last-exit, contract and orchestrator lock files).
  DAILY_SIDECARS (dict[str, str]): Sidecar kind to basename under
    ``daily_archive_dir``.
  LAST_EXIT_BASENAME (str): E5 last-exit record basename.
  PERSISTENCE_BASENAME (str): Persistence contract basename.
  ORCHESTRATOR_LOCK_BASENAME (str): Orchestrator flock sidecar basename.
  JOB_STORE_BASENAME (str): Job store snapshot basename.
  QUEUE_DEAD_LETTER_BASENAME (str): Queue dead-letter sidecar basename.
  MANIFEST_SUBDIR (str): Day raw removal manifest directory.
  MEMBERS_SUBDIR (str): Archive members store directory.
  LATE_HOLD_BASENAME (str): Late-segment hold sidecar basename (``entries``
    day -> first pending time).
  INTEGRITY_BASENAME (str): Sealed integrity census basename.
  SALVAGE_DIRNAME (str): Tar salvage backup directory (daily dir).
  SALVAGE_MANIFEST_MAX_BYTES (int): Byte cap for one salvage manifest read.
  JOURNAL_SUFFIX (str): Clone-append journal suffix.
  DECOMP_TMP_SUFFIX (str): Restore temp suffix (``<day>.tar.decomp.tmp``).
  RESUME_PIPELINE_LABEL (str): ``$0`` of the resumed-restore bash pipeline
    (``zstd_cli._decompress_to_path``).
  SEALED_MEMBERS_SUBDIR (str): Sealed member map directory (daily dir).
  RAW_SCAN_TIME_BUDGET_S (float): Wall-clock budget of the sealed-day raw
    listing.
  RAW_STAT_BUDGET (int): ``stat`` calls of the sealed-day raw listing.
  UNCOVERED_CAP (int): Uncovered sealed-day raw rows emitted.
  PRE_RESTORE_INFIX (str): Corrupt-tar safety copy infix.
  RESTORED_MARKER_SUBDIR (str): Restored-tar marker directory (daily dir).
  UNPARSABLE_BASENAME (str): Quarantine manifest basename.
  QUARANTINE_TERMINAL_CLASSES (frozenset[str]): Quarantine classes the
    product never restores.
  JOB_KINDS_LIST (tuple[str, ...]): Job store FIFO list kinds.
  DAY_RE (re.Pattern[str]): Leading ``YYYY-MM-DD`` of a daily file name.
  QUARANTINE_TERMINAL_STATUSES (frozenset[str]): Manifest entry statuses
    whose raw may stay on disk under phase=done.
"""

import argparse
import bisect
import datetime
import json
import os
import re
import sys
import time
import zoneinfo
from typing import Any

SCHEMA_VERSION = 1
ENV_ARCHIVE_DIR = "HPC_SYNC_SMOKE_ARCHIVE_DIR"
ENV_DAILY_ARCHIVE_DIR = "HPC_SYNC_SMOKE_DAILY_ARCHIVE_DIR"

JOB_STORE_MAX_BYTES = 64 * 1024 * 1024
SIDECAR_MAX_BYTES = 16 * 1024 * 1024
SMALL_SIDECAR_MAX_BYTES = 64 * 1024
MANIFEST_HEAD_BYTES = 4096
MANIFEST_FULL_PARSE_MAX_BYTES = 64 * 1024 * 1024
MANIFEST_PARSE_BUDGET_BYTES = 128 * 1024 * 1024
MANIFEST_STAT_BUDGET = 20000
MANIFEST_TIME_BUDGET_S = 20.0
SHARD_FULL_PARSE_MAX_BYTES = 256 * 1024
SHARD_PEEK_BYTES = 8192
LIST_CAP = 200
CMDLINE_MAX_CHARS = 300

# Names below mirror the sync_timedb modules (read, never imported: the
# collector must not pull in sync_timedb or Django).
LAST_EXIT_BASENAME = ".sync_timedb_last_exit.json"
PERSISTENCE_BASENAME = ".sync_timedb_persistence.json"
ORCHESTRATOR_LOCK_BASENAME = ".sync_timedb_orchestrator.fnctl.lock"
JOB_STORE_BASENAME = ".sync_timedb_job_store.json"
QUEUE_DEAD_LETTER_BASENAME = ".sync_timedb_queue_dead_letter.json"
MANIFEST_SUBDIR = ".sync_timedb_day_raw_removal"
MEMBERS_SUBDIR = ".sync_timedb_archive_members"
LATE_HOLD_BASENAME = ".sync_timedb_late_append_hold.json"
INTEGRITY_BASENAME = ".sync_timedb_sealed_integrity.json"
SALVAGE_DIRNAME = ".sync_timedb_tar_salvage"
SALVAGE_MANIFEST_MAX_BYTES = 64 * 1024
JOURNAL_SUFFIX = ".append_journal"
DECOMP_TMP_SUFFIX = ".decomp.tmp"
RESUME_PIPELINE_LABEL = "restore-resume"
SEALED_MEMBERS_SUBDIR = ".sync_timedb_sealed_members"
RAW_SCAN_TIME_BUDGET_S = 20.0
RAW_STAT_BUDGET = 20000
UNCOVERED_CAP = 1000
PRE_RESTORE_INFIX = ".pre-restore."
RESTORED_MARKER_SUBDIR = ".sync_timedb_restored_tars"
UNPARSABLE_BASENAME = ".sync_timedb_unparsable_raw.json"
QUARANTINE_TERMINAL_CLASSES = frozenset({"parse", "empty", "exhausted"})

# sync_timedb_persistence.PERSISTENCE_ARTIFACT_REGISTRY plus the
# unregistered self-validating files.
REGISTRY_SIDECARS: dict[str, str] = {
  "ingest_checkpoint": ".sync_timedb_state.json",
  "archive_dead_letter": ".sync_timedb_dead_letter.json",
  "queue_dead_letter": QUEUE_DEAD_LETTER_BASENAME,
  "archive_maint_hints": ".sync_archive_maint_hints.json",
  "day_close_manifest": ".sync_timedb_async_day_close.json",
  "day_raw_removal_dir": MANIFEST_SUBDIR,
  "unparsable_raw": UNPARSABLE_BASENAME,
  "zero_host_ingest_mark": ".sync_timedb_zero_host_ingest_mark.json",
  "file_complete_ingest_mark": ".sync_timedb_file_complete_ingest_mark.json",
  "job_store_snapshot": JOB_STORE_BASENAME,
  "archive_members_store_dir": MEMBERS_SUBDIR,
  "late_append_hold": LATE_HOLD_BASENAME,
  "last_exit": LAST_EXIT_BASENAME,
  "persistence_contract": PERSISTENCE_BASENAME,
  "orchestrator_lock": ORCHESTRATOR_LOCK_BASENAME,
}
DAILY_SIDECARS: dict[str, str] = {
  "sealed_integrity": INTEGRITY_BASENAME,
  "tar_salvage_dir": SALVAGE_DIRNAME,
}

JOB_KINDS_LIST = ("discover", "append", "day_close")
DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.")
QUARANTINE_TERMINAL_STATUSES = frozenset(
  {"skipped_quarantine", "skipped_active_segment"}
)
_PHASE_RE = re.compile(rb'"phase"\s*:\s*"([a-z_]+)"')
_REVERIFY_RE = re.compile(rb'"reverify_cycles"\s*:\s*(\d+)')
_DEGRADED_RE = re.compile(rb'"degraded"\s*:\s*(true|false)')
_DAY_SKIP_RE = re.compile(rb'"day_skip"\s*:\s*(null|\{[^{}]*\})')


def _stat_entry(path: str) -> dict:
  """Return presence, kind, size and mtime of one path (no following).

  Args:
    path (str): Path to ``lstat``.

  Returns:
    dict: ``present``, ``is_dir``, ``size``, ``mtime`` (None when absent).

  Examples:
    >>> _stat_entry("/nonexistent-x")["present"]
    False
  """
  try:
    st = os.lstat(path)
  except OSError:
    return {"present": False, "is_dir": False, "size": None, "mtime": None}
  return {
    "present": True,
    "is_dir": os.path.isdir(path),
    "size": int(st.st_size),
    "mtime": float(st.st_mtime),
  }


def _read_capped(path: str, cap: int) -> tuple[bytes | None, str | None]:
  """Read a whole file when it is at most ``cap`` bytes.

  Args:
    path (str): File to read.
    cap (int): Byte cap.

  Returns:
    tuple[bytes | None, str | None]: ``(data, None)``, or ``(None, reason)``
    with reason ``absent``, ``over_cap size=N cap=M`` or ``unreadable: ...``.

  Examples:
    >>> _read_capped("/nonexistent-x", 10)
    (None, 'absent')
  """
  try:
    size = os.path.getsize(path)
  except FileNotFoundError:
    return None, "absent"
  except OSError as exc:
    return None, f"unreadable: {type(exc).__name__}"
  if size > cap:
    return None, f"over_cap size={size} cap={cap}"
  try:
    with open(path, "rb") as fh:
      return fh.read(cap + 1), None
  except OSError as exc:
    return None, f"unreadable: {type(exc).__name__}"


def _load_json_capped(path: str, cap: int) -> tuple[Any, str | None]:
  """Parse a JSON file of at most ``cap`` bytes.

  Args:
    path (str): JSON file.
    cap (int): Byte cap.

  Returns:
    tuple[Any, str | None]: ``(document, None)`` or ``(None, reason)``.

  Examples:
    >>> _load_json_capped("/nonexistent-x", 10)
    (None, 'absent')
  """
  data, reason = _read_capped(path, cap)
  if data is None:
    return None, reason
  try:
    return json.loads(data.decode("utf-8")), None
  except (UnicodeDecodeError, ValueError) as exc:
    return None, f"invalid_json: {type(exc).__name__}"


def _head_tail(path: str, size: int, peek: int) -> bytes:
  """Return the first and last ``peek`` bytes of a file, joined.

  Args:
    path (str): File to read.
    size (int): Its size in bytes.
    peek (int): Bytes from each end.

  Returns:
    bytes: Head bytes, a newline, tail bytes.

  Raises:
    OSError: When the file cannot be read.

  Examples:
    >>> _head_tail("/dev/null", 0, 4)
    b'\\n'
  """
  with open(path, "rb") as fh:
    head = fh.read(peek)
    if size <= 2 * peek:
      return head + b"\n" + fh.read()
    fh.seek(max(0, size - peek))
    return head + b"\n" + fh.read(peek)


def _int_or_none(value: Any) -> int | None:
  """Return ``value`` when it is a JSON integer (not a bool), else None.

  Args:
    value (Any): Decoded JSON value.

  Returns:
    int | None: The integer, or None.

  Examples:
    >>> _int_or_none(3), _int_or_none("3"), _int_or_none(True)
    (3, None, None)
  """
  if isinstance(value, bool) or not isinstance(value, int):
    return None
  return value


def _float_or_none(value: Any) -> float | None:
  """Return ``value`` as a float when it is a JSON number, else None.

  Args:
    value (Any): Decoded JSON value.

  Returns:
    float | None: The number, or None.

  Examples:
    >>> _float_or_none(2), _float_or_none(None)
    (2.0, None)
  """
  if isinstance(value, bool) or not isinstance(value, int | float):
    return None
  return float(value)


def _capped(items: list, cap: int = LIST_CAP) -> tuple[list, int]:
  """Split a list into its first ``cap`` items and the overflow count.

  Args:
    items (list): Items to emit.
    cap (int): Maximum kept.

  Returns:
    tuple[list, int]: Kept items and how many were dropped.

  Examples:
    >>> _capped([1, 2, 3], 2)
    ([1, 2], 1)
  """
  return items[:cap], max(0, len(items) - cap)


def _day_of(name: str) -> str | None:
  """Return the leading ``YYYY-MM-DD`` of a daily file name.

  Args:
    name (str): Basename such as ``2026-11-01.tar.zst``.

  Returns:
    str | None: The day, or None.

  Examples:
    >>> _day_of("2026-11-01.tar.decomp.tmp")
    '2026-11-01'
  """
  m = DAY_RE.match(name)
  return m.group(1) if m else None


def resolve_paths(args: argparse.Namespace, col: _Collector) -> dict:  # noqa: F821
  """Resolve archive paths and the two day-close settings.

  Args:
    args (argparse.Namespace): Parsed CLI options.
    col (_Collector): Error sink.

  Returns:
    dict: ``archive_dir``, ``daily_archive_dir`` (str | None), ``config``
    section (``source``, ``seal_quiet_h``, ``keep_uncompressed_tar``), and
    ``scratch_max_idle_h`` (float | None), ``timezone`` and
    ``host_name_ext`` (str | None) and ``reverify_cap`` (int | None), which
    the sections that use them record.

  Examples:
    >>> ns = argparse.Namespace(archive_dir="/a", daily_archive_dir="/d")
    >>> resolve_paths(ns, _Collector())["archive_dir"]
    '/a'
  """
  archive = args.archive_dir or os.environ.get(ENV_ARCHIVE_DIR) or None
  daily = args.daily_archive_dir or os.environ.get(ENV_DAILY_ARCHIVE_DIR)
  daily = daily or None
  source = "cli_or_env" if archive and daily else "conf_parser"
  config: dict = {
    "source": source,
    "seal_quiet_h": None,
    "keep_uncompressed_tar": None,
  }
  extra: dict = {
    "scratch_max_idle_h": None,
    "timezone": None,
    "host_name_ext": None,
    "reverify_cap": None,
  }
  try:
    from hpcperfstats.dbload.lib import conf_parser as cfg
  except Exception as exc:
    col.note("config", exc)
    cfg = None
  if cfg is not None:
    for key, getter in (
      ("archive_dir", "get_archive_dir_path"),
      ("daily_archive_dir", "get_daily_archive_dir_path"),
      ("seal_quiet_h", "get_sync_seal_quiet_hours"),
      ("keep_uncompressed_tar", "get_archive_keep_uncompressed_tar"),
      ("scratch_max_idle_h", "get_sync_archive_scratch_max_idle_hours"),
      ("timezone", "get_timezone"),
      ("host_name_ext", "get_host_name_ext"),
      ("reverify_cap", "get_sync_noprogress_escalate_after"),
    ):
      if key == "archive_dir" and archive:
        continue
      if key == "daily_archive_dir" and daily:
        continue
      try:
        value = getattr(cfg, getter)()
      except Exception as exc:
        # An INI without [DEFAULT] timezone (tests) leaves the day bounds on
        # the collector's local time; Django refuses to start without it.
        # Without host_name_ext the raw scan keeps every host directory.
        if key not in ("timezone", "host_name_ext"):
          col.note("config", exc)
        continue
      if key == "archive_dir":
        archive = str(value or "") or None
      elif key == "daily_archive_dir":
        daily = str(value or "") or None
      elif key == "seal_quiet_h":
        config[key] = float(value)
      elif key == "scratch_max_idle_h":
        extra[key] = float(value)
      elif key == "reverify_cap":
        extra[key] = int(value)
      elif key in ("timezone", "host_name_ext"):
        extra[key] = str(value or "").strip() or None
      else:
        config[key] = bool(value)
  if archive:
    archive = os.path.normpath(archive)
  if daily:
    daily = os.path.normpath(daily)
  return {
    "archive_dir": archive,
    "daily_archive_dir": daily,
    "config": config,
    **extra,
  }


def collect_sidecars(archive_dir: str | None, daily_dir: str | None) -> dict:
  """Stat every known sidecar file and directory.

  Args:
    archive_dir (str | None): Archive directory.
    daily_dir (str | None): Daily archive directory.

  Returns:
    dict: Sidecar kind to ``_stat_entry`` dict (with ``path``).

  Examples:
    >>> collect_sidecars(None, None)
    {}
  """
  out: dict = {}
  for base, names in (
    (archive_dir, REGISTRY_SIDECARS),
    (daily_dir, DAILY_SIDECARS),
  ):
    if not base:
      continue
    for kind, name in names.items():
      path = os.path.join(base, name)
      out[kind] = dict(_stat_entry(path), path=path)
  return out


def collect_last_exit(archive_dir: str | None) -> dict:
  """Read the E5 last-exit record (``.sync_timedb_last_exit.json``).

  Args:
    archive_dir (str | None): Archive directory.

  Returns:
    dict: ``present``, ``mtime``, ``record`` (the JSON object or None),
    ``invalid`` (reason or None); or ``skipped``.

  Examples:
    >>> collect_last_exit(None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  path = os.path.join(archive_dir, LAST_EXIT_BASENAME)
  st = _stat_entry(path)
  out = {"present": st["present"], "mtime": st["mtime"], "record": None}
  out["invalid"] = None
  if not st["present"]:
    return out
  doc, reason = _load_json_capped(path, SMALL_SIDECAR_MAX_BYTES)
  if reason:
    out["invalid"] = reason
  elif not isinstance(doc, dict):
    out["invalid"] = "not_an_object"
  else:
    out["record"] = doc
  return out


def collect_persistence(archive_dir: str | None) -> dict:
  """Read the persistence contract record (version and write time).

  Args:
    archive_dir (str | None): Archive directory.

  Returns:
    dict: ``present``, ``mtime``, ``contract_version``, ``written_at``; or
    ``skipped``.

  Examples:
    >>> collect_persistence(None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  path = os.path.join(archive_dir, PERSISTENCE_BASENAME)
  st = _stat_entry(path)
  out = {
    "present": st["present"],
    "mtime": st["mtime"],
    "contract_version": None,
    "written_at": None,
  }
  if not st["present"]:
    return out
  doc, reason = _load_json_capped(path, SMALL_SIDECAR_MAX_BYTES)
  if reason or not isinstance(doc, dict):
    return _skipped(reason or "not_an_object")  # noqa: F821
  out["contract_version"] = _int_or_none(doc.get("contract_version"))
  out["written_at"] = _float_or_none(doc.get("written_at"))
  return out


def collect_job_store(archive_dir: str | None, cap: int, now: float) -> dict:
  """Count the job store snapshot's queues (byte-capped).

  Args:
    archive_dir (str | None): Archive directory.
    cap (int): Byte cap; a larger snapshot is ``skipped``.
    now (float): Collection time (unix seconds).

  Returns:
    dict: ``present``, ``size``, ``mtime``, ``age_s``,
    ``contract_version``, ``schema_version``, ``ingest_queued``,
    ``lists`` / ``pending`` (kind to count), ``pending_not_listed`` (kind
    to count of dedupe entries with no list element), ``payloads``; or
    ``skipped``.

  Examples:
    >>> collect_job_store(None, 1, 0.0)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  path = os.path.join(archive_dir, JOB_STORE_BASENAME)
  st = _stat_entry(path)
  if not st["present"]:
    return {
      "present": False,
      "size": None,
      "mtime": None,
      "age_s": None,
      "contract_version": None,
      "schema_version": None,
      "ingest_queued": 0,
      "lists": dict.fromkeys(JOB_KINDS_LIST, 0),
      "pending": dict.fromkeys(JOB_KINDS_LIST, 0),
      "pending_not_listed": dict.fromkeys(JOB_KINDS_LIST, 0),
      "payloads": 0,
    }
  doc, reason = _load_json_capped(path, cap)
  if reason:
    return _skipped(f"job store {reason}")  # noqa: F821
  if not isinstance(doc, dict):
    return _skipped("job store not_an_object")  # noqa: F821
  lists = doc.get("lists") or {}
  pending = doc.get("pending") or {}
  ingest = doc.get("ingest") or {}
  list_counts = {k: len(lists.get(k) or []) for k in JOB_KINDS_LIST}
  pending_counts = {k: len(pending.get(k) or []) for k in JOB_KINDS_LIST}
  not_listed = {}
  for kind in JOB_KINDS_LIST:
    listed = {str(x) for x in (lists.get(kind) or [])}
    not_listed[kind] = sum(
      1 for x in (pending.get(kind) or []) if str(x) not in listed
    )
  return {
    "present": True,
    "size": st["size"],
    "mtime": st["mtime"],
    "age_s": round(now - st["mtime"], 3),
    "contract_version": _int_or_none(doc.get("contract_version")),
    "schema_version": _int_or_none(doc.get("schema_version")),
    "ingest_queued": len(ingest) if isinstance(ingest, dict) else 0,
    "lists": list_counts,
    "pending": pending_counts,
    "pending_not_listed": not_listed,
    "payloads": len(doc.get("payloads") or {}),
  }


def _identity_day(identity: str) -> str | None:
  """Return the local calendar day of a raw path's epoch file name.

  Mirrors ``remainder_day_for_identity`` for epoch-named raw files (a
  ``path|size|mtime`` suffix is stripped); other names are not resolved
  (the product would ``stat`` them, the collector does not).

  Args:
    identity (str): Ingest or append identity.

  Returns:
    str | None: ``YYYY-MM-DD``, or None.

  Examples:
    >>> _identity_day("/a/host/not-an-epoch") is None
    True
  """
  path = str(identity or "").split("|", 1)[0]
  try:
    stamp = time.localtime(int(os.path.basename(path)))
  except TypeError, ValueError, OverflowError, OSError:
    return None
  return time.strftime("%Y-%m-%d", stamp)


def _day_end_epoch(day: str) -> float:
  """Return the unix time of a day's local end (next local midnight).

  Args:
    day (str): ``YYYY-MM-DD``.

  Returns:
    float: Unix seconds.

  Examples:
    >>> _day_end_epoch("2026-08-02") - _day_end_epoch("2026-08-01")
    86400.0
  """
  y, m, d = (int(x) for x in day.split("-"))
  return time.mktime((y, m, d + 1, 0, 0, 0, 0, 0, -1))


def seal_quiet_wait_reason(
  day: str,
  *,
  last_append_ts: float | None,
  pending: int,
  now: float,
  quiet_hours: float,
) -> str:
  """Return why a day may not seal yet, or ``""`` when it is quiet.

  Twin of ``sync_timedb_job_reconstruct.seal_quiet_wait_reason`` (the
  collector imports no sync_timedb code): pending work blocks; otherwise
  the day needs ``quiet_hours`` past the later of its end and its last
  append.

  Args:
    day (str): ``YYYY-MM-DD``.
    last_append_ts (float | None): Last append stamp (or tar mtime).
    pending (int): Ingest/append work held for the day.
    now (float): Unix time.
    quiet_hours (float): ``sync_seal_quiet_hours``.

  Returns:
    str: ``append_pending``, ``quiet_wait`` or ``""``.

  Examples:
    >>> seal_quiet_wait_reason(
    ...   "2026-08-01", last_append_ts=None, pending=2, now=0.0, quiet_hours=1
    ... )
    'append_pending'
  """
  if pending > 0:
    return "append_pending"
  start = max(_day_end_epoch(day), float(last_append_ts or 0.0))
  return "" if now >= start + float(quiet_hours) * 3600.0 else "quiet_wait"


def collect_seal_wait(
  archive_dir: str | None,
  daily_dir: str | None,
  quiet_hours: float | None,
  cap: int,
  now: float,
) -> dict:
  """Judge the seal quiet rule for every daily archive day.

  Inputs are the persisted job store snapshot (``last_append`` stamps,
  queued ingest and append identities), the live (non-terminal) ingest and
  append dead letters, and each open tar's mtime when a day has no stamp.
  In-flight claims are not in the snapshot, so a day whose only work is in
  flight reads as quiet here; the daemon's status ``days_seal_quiet=`` is
  the authority when present.

  Args:
    archive_dir (str | None): Archive directory (snapshot, dead letters).
    daily_dir (str | None): Daily archive directory.
    quiet_hours (float | None): ``sync_seal_quiet_hours``.
    cap (int): Job store byte cap.
    now (float): Collection time.

  Returns:
    dict: ``quiet_h``, ``checked`` (days judged) and ``waiting`` (day ->
    ``append_pending`` / ``quiet_wait`` for every day not quiet); or
    ``skipped``.

  Examples:
    >>> collect_seal_wait(None, None, 24.0, 1, 0.0)
    {'skipped': 'archive_dir or daily_archive_dir unknown'}
  """
  if not archive_dir or not daily_dir:
    return _skipped("archive_dir or daily_archive_dir unknown")  # noqa: F821
  if quiet_hours is None:
    return _skipped("sync_seal_quiet_hours unknown")  # noqa: F821
  days: dict[str, float | None] = {}
  if os.path.isdir(daily_dir):
    with os.scandir(daily_dir) as it:
      for entry in it:
        day = _day_of(entry.name)
        if not day or entry.name not in (
          f"{day}.tar",
          f"{day}.tar.zst",
          f"{day}.tar.gz",
        ):
          continue
        days.setdefault(day, None)
        if entry.name == f"{day}.tar":
          days[day] = entry.stat(follow_symlinks=False).st_mtime
  doc: Any = {}
  path = os.path.join(archive_dir, JOB_STORE_BASENAME)
  if os.path.exists(path):
    doc, reason = _load_json_capped(path, cap)
    if reason:
      return _skipped(f"job store {reason}")  # noqa: F821
  doc = doc if isinstance(doc, dict) else {}
  pending: dict[str, int] = {}
  queued = list((doc.get("ingest") or {}).keys())
  queued += list((doc.get("lists") or {}).get("append") or [])
  dl_path = os.path.join(archive_dir, QUEUE_DEAD_LETTER_BASENAME)
  if os.path.exists(dl_path):
    dl, reason = _load_json_capped(dl_path, SIDECAR_MAX_BYTES)
    if reason:
      return _skipped(f"queue dead letter {reason}")  # noqa: F821
    entries = dl.get("entries") if isinstance(dl, dict) else dl
    queued += [
      str(e.get("identity") or "")
      for e in entries or []
      if isinstance(e, dict)
      and e.get("kind") in ("ingest", "append")
      and not e.get("terminal")
    ]
  for ident in queued:
    day = _identity_day(ident)
    if day:
      pending[day] = pending.get(day, 0) + 1
  stamps = doc.get("last_append") or {}
  waiting = {}
  for day, tar_mtime in sorted(days.items()):
    last = _float_or_none(stamps.get(day))
    reason = seal_quiet_wait_reason(
      day,
      last_append_ts=tar_mtime if last is None else last,
      pending=pending.get(day, 0),
      now=now,
      quiet_hours=quiet_hours,
    )
    if reason:
      waiting[day] = reason
  return {"quiet_h": quiet_hours, "checked": len(days), "waiting": waiting}


def collect_dead_letters(archive_dir: str | None, now: float) -> dict:
  """Count queue dead letters by kind, live versus terminal.

  ``overdue`` counts live entries the readmit pass owes now: not terminal,
  not parked (``space`` or ``owner_day``), ``readmit_at <= now`` and not
  readmitted since (``readmitted_at < readmit_at``); an entry with no
  ``readmit_at`` (legacy) is not counted.

  Args:
    archive_dir (str | None): Archive directory.
    now (float): Collection time (Unix seconds).

  Returns:
    dict: ``present``, ``total``, ``live``, ``terminal``, ``space``,
    ``overdue``, ``by_kind`` (kind to ``{"live", "terminal"}``),
    ``terminal_entries``
    (first ``LIST_CAP``: kind, identity, reason, recorded_at, cycle),
    ``terminal_truncated``; or ``skipped``.

  Examples:
    >>> collect_dead_letters(None, 0.0)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  path = os.path.join(archive_dir, QUEUE_DEAD_LETTER_BASENAME)
  empty = {
    "present": False,
    "total": 0,
    "live": 0,
    "terminal": 0,
    "space": 0,
    "overdue": 0,
    "by_kind": {},
    "terminal_entries": [],
    "terminal_truncated": 0,
  }
  if not os.path.exists(path):
    return empty
  doc, reason = _load_json_capped(path, SIDECAR_MAX_BYTES)
  if reason:
    return _skipped(f"queue dead letter {reason}")  # noqa: F821
  entries = doc.get("entries") if isinstance(doc, dict) else doc
  if not isinstance(entries, list):
    return _skipped("queue dead letter has no entries list")  # noqa: F821
  out = dict(empty, present=True)
  terminal_items = []
  by_kind: dict = {}
  for e in entries:
    if not isinstance(e, dict):
      continue
    kind = str(e.get("kind") or "")
    bucket = by_kind.setdefault(kind, {"live": 0, "terminal": 0})
    out["total"] += 1
    if e.get("space"):
      out["space"] += 1
    if e.get("terminal"):
      out["terminal"] += 1
      bucket["terminal"] += 1
      terminal_items.append(
        {
          "kind": kind,
          "identity": str(e.get("identity") or "")[:500],
          "reason": str(e.get("reason") or "")[:200],
          "recorded_at": _float_or_none(e.get("recorded_at")),
          "cycle": _int_or_none(e.get("cycle")),
        }
      )
    else:
      out["live"] += 1
      bucket["live"] += 1
      readmit_at = _float_or_none(e.get("readmit_at"))
      if (
        readmit_at is not None
        and readmit_at <= now
        and not e.get("space")
        and not e.get("owner_day")
        and (_float_or_none(e.get("readmitted_at")) or 0.0) < readmit_at
      ):
        out["overdue"] += 1
  out["by_kind"] = by_kind
  out["terminal_entries"], out["terminal_truncated"] = _capped(terminal_items)
  return out


def _entry_raw_path(key: str, entry: dict, archive_dir: str) -> str:
  """Return a manifest entry's raw path, relative paths under the archive.

  Args:
    key (str): Manifest ``entries`` key.
    entry (dict): The entry; its ``path`` wins over the key.
    archive_dir (str): Archive directory for relative paths.

  Returns:
    str: Absolute raw path.

  Examples:
    >>> _entry_raw_path("h1/1", {}, "/a")
    '/a/h1/1'
    >>> _entry_raw_path("x", {"path": "/r/1"}, "/a")
    '/r/1'
  """
  raw = str(entry.get("path") or key)
  return raw if os.path.isabs(raw) else os.path.join(archive_dir, raw)


def _manifest_phase(path: str, size: int) -> tuple[str | None, Any]:
  """Return a manifest's top-level ``phase`` and, when small, its document.

  ``_new_manifest`` writes ``phase`` before ``entries``, so the head of a
  large file holds it; a match after ``"entries"`` is ignored.

  Args:
    path (str): Manifest JSON path.
    size (int): Its size.

  Returns:
    tuple[str | None, Any]: Phase (None when unknown) and the parsed
    document (None unless the file was small enough to parse).

  Raises:
    OSError: When the file cannot be read.

  Examples:
    >>> _manifest_phase("/dev/null", 0)
    (None, None)
  """
  if size <= MANIFEST_HEAD_BYTES * 4:
    doc, _reason = _load_json_capped(path, MANIFEST_HEAD_BYTES * 4)
    if isinstance(doc, dict):
      return str(doc.get("phase") or "") or None, doc
    return None, None
  with open(path, "rb") as fh:
    head = fh.read(MANIFEST_HEAD_BYTES)
  m = _PHASE_RE.search(head)
  entries_at = head.find(b'"entries"')
  if m and (entries_at < 0 or m.start() < entries_at):
    return m.group(1).decode("ascii"), None
  return None, None


def collect_manifests(archive_dir: str | None) -> dict:
  """List day raw removal manifests; check phase=done days for raw on disk.

  phase=done manifests are checked newest day first, each parsed in full
  within ``MANIFEST_PARSE_BUDGET_BYTES``, ``MANIFEST_STAT_BUDGET`` and
  ``MANIFEST_TIME_BUDGET_S``; days past the budget are counted in
  ``done_unchecked``. An entry counts as raw on disk when its path still
  exists and its status is not quarantine-terminal; ``verified_pending``
  counts verified entries not marked deleted. Open days are stat-checked
  first, sharing the stat and time budgets: ``verified_on_disk`` counts
  their verified, not deleted entries whose raw path still exists.

  Args:
    archive_dir (str | None): Archive directory.

  Returns:
    dict: ``present``, ``count``, ``by_phase``, ``not_done`` (day, phase,
    mtime, ``verified_pending`` or None past the parse budget,
    ``verified_on_disk`` or None past any budget; capped),
    ``done_days`` (every phase=done day),
    ``done_checked``, ``done_unchecked``,
    ``done_raw_on_disk`` (day, raw_on_disk, verified_pending,
    raw_unchecked = entries past the stat budget, sample; capped), ``budget_exhausted``; or ``skipped``.

  Examples:
    >>> collect_manifests(None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  folder = os.path.join(archive_dir, MANIFEST_SUBDIR)
  out: dict = {
    "present": os.path.isdir(folder),
    "count": 0,
    "by_phase": {},
    "not_done": [],
    "not_done_truncated": 0,
    "done_days": [],
    "done_checked": 0,
    "done_unchecked": 0,
    "done_raw_on_disk": [],
    "done_raw_on_disk_truncated": 0,
    "budget_exhausted": None,
  }
  if not out["present"]:
    return out
  rows = []
  with os.scandir(folder) as it:
    for entry in it:
      day = _day_of(entry.name)
      if not day or not entry.name.endswith(".json") or not entry.is_file():
        continue
      st = entry.stat()
      rows.append((day, entry.path, int(st.st_size), float(st.st_mtime)))
  rows.sort(reverse=True)
  done = []
  not_done = []
  parse_left = MANIFEST_PARSE_BUDGET_BYTES
  stat_left = MANIFEST_STAT_BUDGET
  deadline = time.monotonic() + MANIFEST_TIME_BUDGET_S
  for day, path, size, mtime in rows:
    out["count"] += 1
    try:
      phase, doc = _manifest_phase(path, size)
    except OSError:
      phase, doc = None, None
    if (
      phase is None
      and doc is None
      and size <= min(parse_left, MANIFEST_FULL_PARSE_MAX_BYTES)
    ):
      # ``phase`` was not in the head (unusual key order): parse in full.
      parse_left -= size
      doc, _reason = _load_json_capped(path, MANIFEST_FULL_PARSE_MAX_BYTES)
      if isinstance(doc, dict):
        phase = str(doc.get("phase") or "") or None
    key = phase or "unknown"
    out["by_phase"][key] = out["by_phase"].get(key, 0) + 1
    if phase == "done":
      done.append((day, path, size, doc))
      continue
    if doc is None and size <= min(parse_left, MANIFEST_FULL_PARSE_MAX_BYTES):
      parse_left -= size
      doc, _reason = _load_json_capped(path, MANIFEST_FULL_PARSE_MAX_BYTES)
    entries = doc.get("entries") if isinstance(doc, dict) else None
    pending = on_disk = None
    if isinstance(entries, dict):
      pending = on_disk = 0
      for raw_key, e in entries.items():
        if not (
          isinstance(e, dict)
          and e.get("status") == "verified"
          and e.get("deleted") is not True
        ):
          continue
        pending += 1
        if out["budget_exhausted"] is None:
          if time.monotonic() > deadline:
            out["budget_exhausted"] = "time"
          elif stat_left <= 0:
            out["budget_exhausted"] = "stat"
        if out["budget_exhausted"] is not None:
          on_disk = None
        elif on_disk is not None:
          stat_left -= 1
          on_disk += os.path.lexists(_entry_raw_path(raw_key, e, archive_dir))
    not_done.append(
      {
        "day": day,
        "phase": key,
        "mtime": mtime,
        "verified_pending": pending,
        "verified_on_disk": on_disk,
      }
    )
  out["not_done"], out["not_done_truncated"] = _capped(not_done)
  out["done_days"] = sorted(d for d, _p, _s, _doc in done)
  flagged = []
  for day, path, size, doc in done:
    if out["budget_exhausted"] is None:
      if time.monotonic() > deadline:
        out["budget_exhausted"] = "time"
      elif stat_left <= 0:
        out["budget_exhausted"] = "stat"
      elif doc is None and (
        size > MANIFEST_FULL_PARSE_MAX_BYTES or size > parse_left
      ):
        out["budget_exhausted"] = "bytes"
    if out["budget_exhausted"] is not None:
      out["done_unchecked"] += 1
      continue
    if doc is None:
      parse_left -= size
      doc, _reason = _load_json_capped(path, MANIFEST_FULL_PARSE_MAX_BYTES)
    entries = (doc or {}).get("entries") if isinstance(doc, dict) else None
    if not isinstance(entries, dict):
      out["done_checked"] += 1
      continue
    raw_on_disk = 0
    pending = 0
    unchecked = 0
    sample = []
    for key, entry in entries.items():
      if not isinstance(entry, dict):
        continue
      status = str(entry.get("status") or "")
      if status == "verified" and entry.get("deleted") is not True:
        pending += 1
      if status in QUARANTINE_TERMINAL_STATUSES:
        continue
      if stat_left <= 0:
        unchecked += 1
        continue
      raw = _entry_raw_path(key, entry, archive_dir)
      stat_left -= 1
      if os.path.lexists(raw):
        raw_on_disk += 1
        if len(sample) < 5:
          sample.append(raw)
    out["done_checked"] += 1
    if raw_on_disk or pending:
      flagged.append(
        {
          "day": day,
          "raw_on_disk": raw_on_disk,
          "verified_pending": pending,
          "raw_unchecked": unchecked,
          "sample": sample,
        }
      )
  out["done_raw_on_disk"], out["done_raw_on_disk_truncated"] = _capped(flagged)
  return out


def _shard_flags(path: str, size: int) -> tuple[bool, dict | None]:
  """Return a members shard's ``degraded`` flag and ``day_skip`` payload.

  Small shards are parsed in full; larger ones are read at head and tail
  (``persist_day`` writes the flags after ``identities``; the head covers
  a writer that puts them first).

  Args:
    path (str): Shard JSON path.
    size (int): Its size.

  Returns:
    tuple[bool, dict | None]: ``degraded`` and the ``day_skip`` dict.

  Raises:
    OSError: When the file cannot be read.

  Examples:
    >>> _shard_flags("/dev/null", 0)
    (False, None)
  """
  if size <= SHARD_FULL_PARSE_MAX_BYTES:
    doc, _reason = _load_json_capped(path, SHARD_FULL_PARSE_MAX_BYTES)
    if not isinstance(doc, dict):
      return False, None
    skip = doc.get("day_skip")
    return bool(doc.get("degraded")), skip if isinstance(skip, dict) else None
  blob = _head_tail(path, size, SHARD_PEEK_BYTES)
  degraded = [m.group(1) for m in _DEGRADED_RE.finditer(blob)]
  skips = [m.group(1) for m in _DAY_SKIP_RE.finditer(blob)]
  skip = None
  if skips and skips[-1] != b"null":
    try:
      parsed = json.loads(skips[-1].decode("utf-8"))
      skip = parsed if isinstance(parsed, dict) else None
    except UnicodeDecodeError, ValueError:
      skip = {"kind": "unparsed"}
  return bool(degraded and degraded[-1] == b"true"), skip


def collect_members_shards(archive_dir: str | None) -> dict:
  """List members store day shards and their degraded / day_skip flags.

  Args:
    archive_dir (str | None): Archive directory.

  Returns:
    dict: ``present``, ``count``, ``total_bytes``, ``degraded``,
    ``day_skip`` (counts), ``flagged`` (day, degraded, day_skip_kind;
    capped), ``flagged_truncated``; or ``skipped``.

  Examples:
    >>> collect_members_shards(None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  folder = os.path.join(archive_dir, MEMBERS_SUBDIR)
  out: dict = {
    "present": os.path.isdir(folder),
    "count": 0,
    "total_bytes": 0,
    "degraded": 0,
    "day_skip": 0,
    "flagged": [],
    "flagged_truncated": 0,
  }
  if not out["present"]:
    return out
  flagged = []
  with os.scandir(folder) as it:
    for entry in sorted(it, key=lambda e: e.name):
      day = _day_of(entry.name)
      if not day or not entry.name.endswith(".json") or not entry.is_file():
        continue
      size = int(entry.stat().st_size)
      out["count"] += 1
      out["total_bytes"] += size
      try:
        degraded, skip = _shard_flags(entry.path, size)
      except OSError:
        continue
      if degraded:
        out["degraded"] += 1
      if skip:
        out["day_skip"] += 1
      if degraded or skip:
        flagged.append(
          {
            "day": day,
            "degraded": degraded,
            "day_skip_kind": str(skip.get("kind") or "") if skip else None,
          }
        )
  out["flagged"], out["flagged_truncated"] = _capped(flagged)
  return out


def collect_integrity(daily_dir: str | None, zst_days: list[str]) -> dict:
  """Summarise the sealed integrity census (one row per checked day).

  Args:
    daily_dir (str | None): Daily archive directory.
    zst_days (list[str]): Days with a ``.tar.zst`` in the daily listing.

  Returns:
    dict: ``present``, ``rows``, ``ok``, ``failed``,
    ``operator_restore_needed`` / ``reseal_from_tar`` (day lists, capped),
    ``unchecked_sealed`` (zst days with no row),
    ``oldest_unchecked_mtime`` (mtime of the longest-waiting unchecked
    ``.tar.zst``, i.e. when it was sealed), ``oldest_checked_at``,
    ``newest_checked_at``; or ``skipped``.

  Examples:
    >>> collect_integrity(None, [])
    {'skipped': 'daily_archive_dir unknown'}
  """
  if not daily_dir:
    return _skipped("daily_archive_dir unknown")  # noqa: F821
  path = os.path.join(daily_dir, INTEGRITY_BASENAME)
  out: dict = {
    "present": os.path.isfile(path),
    "rows": 0,
    "ok": 0,
    "failed": 0,
    "operator_restore_needed": [],
    "reseal_from_tar": [],
    "unchecked_sealed": 0,
    "oldest_unchecked_mtime": None,
    "oldest_checked_at": None,
    "newest_checked_at": None,
  }
  doc: Any = {}
  if out["present"]:
    doc, reason = _load_json_capped(path, SIDECAR_MAX_BYTES)
    if reason:
      return _skipped(f"integrity {reason}")  # noqa: F821
    if not isinstance(doc, dict):
      return _skipped("integrity not_an_object")  # noqa: F821
  checked = []
  restore = []
  reseal = []
  for day, row in sorted(doc.items()):
    if not isinstance(row, dict):
      continue
    out["rows"] += 1
    if row.get("status") == "ok":
      out["ok"] += 1
    else:
      out["failed"] += 1
      if row.get("action") == "operator_restore_needed":
        restore.append(day)
      elif row.get("action") == "reseal_from_tar":
        reseal.append(day)
    at = _float_or_none(row.get("checked_at"))
    if at is not None:
      checked.append(at)
  out["operator_restore_needed"] = _capped(restore)[0]
  out["reseal_from_tar"] = _capped(reseal)[0]
  unchecked = [d for d in zst_days if d not in doc]
  out["unchecked_sealed"] = len(unchecked)
  sealed_at = []
  for day in unchecked:
    try:
      st = os.stat(os.path.join(daily_dir, f"{day}.tar.zst"))
    except OSError:
      continue
    sealed_at.append(float(st.st_mtime))
  if sealed_at:
    out["oldest_unchecked_mtime"] = min(sealed_at)
  if checked:
    out["oldest_checked_at"] = min(checked)
    out["newest_checked_at"] = max(checked)
  return out


def _file_row(entry: os.DirEntry) -> dict:
  """Return name, day, size and mtime of one directory entry.

  Args:
    entry (os.DirEntry): Entry from ``os.scandir``.

  Returns:
    dict: ``name``, ``day``, ``size``, ``mtime``.

  Raises:
    OSError: When the entry vanished before ``stat``.

  Examples:
    >>> _file_row(next(os.scandir("/")))["name"] != ""  # doctest: +SKIP
    True
  """
  st = entry.stat(follow_symlinks=False)
  return {
    "name": entry.name,
    "day": _day_of(entry.name),
    "size": int(st.st_size),
    "mtime": float(st.st_mtime),
  }


def _salvage_covered(
  daily_dir: str, archive_dir: str | None, manifest_name: str
) -> bool | None:
  """Run the product coverage check for one ``restore_failed`` manifest.

  Args:
    daily_dir (str): Daily archive directory.
    archive_dir (str | None): Raw archive directory.
    manifest_name (str): ``<day>.<cut>.json`` salvage manifest name.

  Returns:
    bool | None: The check's answer; None without ``archive_dir`` or when
    the product module cannot be imported or raises.

  Examples:
    >>> _salvage_covered("/no", None, "2026-01-01.1.json") is None
    True
  """
  if not archive_dir:
    return None
  try:
    from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
      restore_failed_salvage_is_covered,
    )

    return restore_failed_salvage_is_covered(
      daily_dir, archive_dir, manifest_name, request_rebuild=False
    )
  except Exception:
    return None


def collect_daily_archive(
  daily_dir: str | None,
  archive_dir: str | None = None,
  scratch_max_idle_h: float | None = None,
) -> dict:
  """Count daily archive files and list scratch / safety leftovers.

  One ``os.scandir`` of the daily directory plus one of its salvage
  directory (each salvage manifest is read, capped); member contents are
  never read. A ``restore_failed`` salvage row adds ``covered``: whether
  the product's ``restore_failed_salvage_is_covered`` finds every dropped
  member in the day's sealed member map at exactly its tail header size
  (None when the check cannot run).

  Args:
    daily_dir (str | None): Daily archive directory.
    archive_dir (str | None): Raw archive directory (day manifests).
    scratch_max_idle_h (float | None): ``sync_archive_scratch_max_idle_hours``
      (the age past which the idle sweep removes a kept resume partial).

  Returns:
    dict: ``present``, ``entries``, ``scratch_max_idle_h``, ``tar``,
    ``tar_zst``, ``tar_gz``,
    ``open_tar`` (tar without zst), ``dual_tar_zst``, and the uncapped day
    lists ``dual_days``, ``zst_days`` and ``days_open``; ``decomp_tmp``,
    ``pre_restore``, ``append_journals``, ``salvage`` (file rows, capped,
    each with a ``*_truncated`` count; a ``decomp_tmp`` row adds
    ``resume_offset`` from ``_resume_offset``; a salvage row adds
    ``status``, the ``status`` of its ``<day>.<cut>.json`` manifest, None when absent); or
    ``skipped``.

  Examples:
    >>> collect_daily_archive(None)
    {'skipped': 'daily_archive_dir unknown'}
  """
  if not daily_dir:
    return _skipped("daily_archive_dir unknown")  # noqa: F821
  out: dict = {
    "present": os.path.isdir(daily_dir),
    "entries": 0,
    "scratch_max_idle_h": scratch_max_idle_h,
  }
  tars: set[str] = set()
  zsts: set[str] = set()
  gzs: set[str] = set()
  lists: dict[str, list] = {
    "decomp_tmp": [],
    "pre_restore": [],
    "append_journals": [],
    "salvage": [],
  }
  if out["present"]:
    with os.scandir(daily_dir) as it:
      for entry in it:
        out["entries"] += 1
        name = entry.name
        day = _day_of(name)
        if not day:
          continue
        if name == f"{day}.tar":
          tars.add(day)
        elif name == f"{day}.tar.zst":
          zsts.add(day)
        elif name == f"{day}.tar.gz":
          gzs.add(day)
        elif name.endswith(DECOMP_TMP_SUFFIX):
          lists["decomp_tmp"].append(_file_row(entry))
        elif PRE_RESTORE_INFIX in name:
          lists["pre_restore"].append(_file_row(entry))
        elif name.endswith(JOURNAL_SUFFIX):
          lists["append_journals"].append(_file_row(entry))
    salvage = os.path.join(daily_dir, SALVAGE_DIRNAME)
    if os.path.isdir(salvage):
      with os.scandir(salvage) as it:
        rows = [_file_row(entry) for entry in it]
      for row in rows:
        stem = row["name"].rsplit(".", 1)[0]
        doc, _reason = _load_json_capped(
          os.path.join(salvage, stem + ".json"), SALVAGE_MANIFEST_MAX_BYTES
        )
        row["status"] = doc.get("status") if isinstance(doc, dict) else None
        if row["status"] == "restore_failed" and row["name"].endswith(".json"):
          row["covered"] = _salvage_covered(daily_dir, archive_dir, row["name"])
        lists["salvage"].append(row)
  dual = sorted(tars & zsts)
  out.update(
    {
      "tar": len(tars),
      "tar_zst": len(zsts),
      "tar_gz": len(gzs),
      "open_tar": len(tars - zsts),
      "dual_tar_zst": len(dual),
      "dual_days": dual,
      "zst_days": sorted(zsts),
      "days_open": sorted(tars - zsts),
    }
  )
  for row in lists["decomp_tmp"]:
    row["resume_offset"] = _resume_offset(daily_dir, row)
  for key, rows in lists.items():
    rows.sort(key=lambda r: r["name"])
    out[key], out[f"{key}_truncated"] = _capped(rows)
  return out


def _resume_offset(daily_dir: str, row: dict) -> int | None:
  """Run the product resume check for one restore temp.

  Args:
    daily_dir (str): Daily archive directory.
    row (dict): ``decomp_tmp`` file row (``name``, ``day``).

  Returns:
    int | None: ``zstd_cli.resume_offset`` (0 when the temp is no resume
    point), or None when the product module cannot be imported or raises.

  Examples:
    >>> _resume_offset("/no", {"name": "x.decomp.tmp", "day": None})
  """
  if not row.get("day"):
    return None
  try:
    from hpcperfstats.dbload.lib.zstd_cli import resume_offset

    return int(
      resume_offset(
        os.path.join(daily_dir, row["name"]),
        os.path.join(daily_dir, f"{row['day']}.tar.zst"),
      )
    )
  except Exception:
    return None


def _day_bounds(days: list[str], tz_name: str | None) -> list[tuple]:
  """Return ``(start, end, day)`` unix bounds of each day, sorted.

  The pipeline files raw by the site-local day of its digit name
  (``[DEFAULT] timezone``, which Django applies), so the bounds use that
  zone; without one they use the collector's local time.

  Args:
    days (list[str]): ``YYYY-MM-DD`` days.
    tz_name (str | None): IANA zone name, or None.

  Returns:
    list[tuple]: ``(start_epoch, end_epoch, day)`` sorted by start.

  Examples:
    >>> _day_bounds(["2026-01-02"], "UTC")[0][:2]
    (1767312000.0, 1767398400.0)
  """
  zone = None
  if tz_name:
    try:
      zone = zoneinfo.ZoneInfo(tz_name)
    except zoneinfo.ZoneInfoNotFoundError, ValueError:
      zone = None
  out = []
  for day in days:
    y, m, d = (int(x) for x in day.split("-"))
    if zone is None:
      start = time.mktime((y, m, d, 0, 0, 0, 0, 0, -1))
      end = _day_end_epoch(day)
    else:
      # Aware datetime arithmetic is wall-clock, so +1 day is the next
      # local midnight across a DST change.
      first = datetime.datetime(y, m, d, tzinfo=zone)
      start = first.timestamp()
      end = (first + datetime.timedelta(days=1)).timestamp()
    out.append((float(start), float(end), day))
  out.sort()
  return out


def _sealed_map(daily_dir: str, day: str) -> tuple[str, dict]:
  """Load a day's sealed member map and check it names the live archive.

  Args:
    daily_dir (str): Daily archive directory.
    day (str): ``YYYY-MM-DD``.

  Returns:
    tuple[str, dict]: ``(status, entries)``: ``ok`` with member key ->
    size, or ``missing`` / ``unreadable`` / ``stale`` (the map names
    another ``.tar.zst`` identity) with no entries.

  Examples:
    >>> _sealed_map("/no", "2026-01-01")
    ('missing', {})
  """
  path = os.path.join(daily_dir, SEALED_MEMBERS_SUBDIR, f"{day}.json")
  if not os.path.isfile(path):
    return "missing", {}
  doc, _reason = _load_json_capped(path, SIDECAR_MAX_BYTES)
  if not isinstance(doc, dict) or not isinstance(doc.get("entries"), dict):
    return "unreadable", {}
  try:
    st = os.stat(os.path.join(daily_dir, f"{day}.tar.zst"))
  except OSError:
    return "stale", {}
  live = {"ino": st.st_ino, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
  if doc.get("zst_identity") != live:
    return "stale", {}
  return "ok", doc["entries"]


def _covered(entries: dict, key: str, size: int) -> bool:
  """Return True when a sealed map holds a copy that covers a raw file.

  Mirrors DL-3 raw coverage without the prefix proof the collector cannot
  run: the member key at the raw size or larger, or a preservation copy
  ``<key>.vN`` at exactly the raw size.

  Args:
    entries (dict): Member key -> size.
    key (str): ``<host>/<epoch>`` member key.
    size (int): Raw file size.

  Returns:
    bool: Whether the archive covers the raw.

  Examples:
    >>> _covered({"h/1": 5}, "h/1", 5), _covered({"h/1": 4}, "h/1", 5)
    (True, False)
    >>> _covered({"h/1": 4, "h/1.v2": 5}, "h/1", 5)
    True
  """
  if int(entries.get(key, -1)) >= size:
    return True
  return any(
    int(v) == size
    for k, v in entries.items()
    if k.startswith(key + ".v") and k[len(key) + 2 :].isdigit()
  )


def collect_sealed_day_raw(
  archive_dir: str | None,
  daily_dir: str | None,
  daily_archive: dict,
  tz_name: str | None,
  host_ext: str | None = None,
) -> dict:
  """List closed raw named for a sealed day whose tar is gone.

  One ``scandir`` per host directory of ``archive_dir``; a digit-named file
  whose local day (``_day_bounds``) has a ``.tar.zst`` and no ``.tar`` is
  stat-checked against that day's sealed member map (``_covered``). The
  host's ``current`` and the digit name it is linked to are skipped (the
  live segment). Days whose map is not ``ok`` are counted, not judged.
  Bounded by ``RAW_SCAN_TIME_BUDGET_S`` and ``RAW_STAT_BUDGET``.

  Args:
    archive_dir (str | None): Raw archive directory.
    daily_dir (str | None): Daily archive directory.
    daily_archive (dict): The ``daily_archive`` section.
    tz_name (str | None): ``[DEFAULT] timezone``.
    host_ext (str | None): ``[DEFAULT] host_name_ext``; when set, only host
      directories ending in it are scanned, as discover and day close do.

  Returns:
    dict: ``timezone`` (the zone of the day bounds), ``zst_only_days``,
    ``hosts_scanned``, ``budget_exhausted``,
    ``days`` (day, sealed_at, map, raw, uncovered, uncovered_bytes;
    capped), ``uncovered`` (path, day, size, mtime; capped at
    ``UNCOVERED_CAP``) with ``*_truncated`` counts; or ``skipped``.

  Examples:
    >>> collect_sealed_day_raw(None, "/d", {}, None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  if not daily_dir or "zst_days" not in daily_archive:
    return _skipped("daily_archive unavailable")  # noqa: F821
  open_days = set(daily_archive.get("days_open") or []) | set(
    daily_archive.get("dual_days") or []
  )
  sealed = [
    d for d in daily_archive.get("zst_days") or [] if d not in open_days
  ]
  out: dict = {
    "timezone": tz_name,
    "zst_only_days": len(sealed),
    "hosts_scanned": 0,
    "budget_exhausted": None,
    "days": [],
    "days_truncated": 0,
    "uncovered": [],
    "uncovered_truncated": 0,
  }
  if not sealed or not os.path.isdir(archive_dir):
    return out
  bounds = _day_bounds(sealed, tz_name)
  starts = [b[0] for b in bounds]
  deadline = time.monotonic() + RAW_SCAN_TIME_BUDGET_S
  stat_left = RAW_STAT_BUDGET
  maps: dict[str, tuple[str, dict]] = {}
  per_day: dict[str, dict] = {}
  uncovered = []
  with os.scandir(archive_dir) as top:
    hosts = [
      e
      for e in top
      if not e.name.startswith(".")
      and (not host_ext or e.name.endswith(host_ext))
      and e.is_dir()
    ]
  for host in hosts:
    if time.monotonic() > deadline:
      out["budget_exhausted"] = "time"
      break
    out["hosts_scanned"] += 1
    try:
      with os.scandir(host.path) as it:
        names = [e for e in it if e.name.isdigit()]
    except OSError:
      continue
    live_ino = None
    for entry in names:
      i = bisect.bisect_right(starts, int(entry.name)) - 1
      if i < 0 or int(entry.name) >= bounds[i][1]:
        continue
      day = bounds[i][2]
      if stat_left <= 0:
        out["budget_exhausted"] = "stat"
        break
      if live_ino is None:
        try:
          live_ino = os.stat(os.path.join(host.path, "current")).st_ino
        except OSError:
          live_ino = -1
      stat_left -= 1
      try:
        st = entry.stat(follow_symlinks=False)
      except OSError:
        continue
      if st.st_ino == live_ino:
        continue
      if day not in maps:
        maps[day] = _sealed_map(daily_dir, day)
      status, entries = maps[day]
      row = per_day.setdefault(
        day, {"raw": 0, "uncovered": 0, "uncovered_bytes": 0}
      )
      row["raw"] += 1
      if status != "ok":
        continue
      if _covered(entries, f"{host.name}/{entry.name}", int(st.st_size)):
        continue
      row["uncovered"] += 1
      row["uncovered_bytes"] += int(st.st_size)
      uncovered.append(
        {
          "path": entry.path,
          "day": day,
          "size": int(st.st_size),
          "mtime": float(st.st_mtime),
        }
      )
    if out["budget_exhausted"] == "stat":
      break
  days = []
  for day in sorted(per_day):
    try:
      sealed_at = os.stat(os.path.join(daily_dir, f"{day}.tar.zst")).st_mtime
    except OSError:
      sealed_at = None
    days.append(
      {"day": day, "sealed_at": sealed_at, "map": maps[day][0], **per_day[day]}
    )
  uncovered.sort(key=lambda r: (r["day"], r["path"]))
  out["days"], out["days_truncated"] = _capped(days)
  out["uncovered"], out["uncovered_truncated"] = _capped(
    uncovered, UNCOVERED_CAP
  )
  return out


def collect_late_hold(archive_dir: str | None) -> dict:
  """Read the late-segment hold sidecar (day -> first pending time).

  Args:
    archive_dir (str | None): Archive directory.

  Returns:
    dict: ``present`` and ``entries`` (day -> unix first pending time;
    unparsable values dropped); or ``skipped``.

  Examples:
    >>> collect_late_hold(None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return _skipped("archive_dir unknown")  # noqa: F821
  path = os.path.join(archive_dir, LATE_HOLD_BASENAME)
  if not os.path.isfile(path):
    return {"present": False, "entries": {}}
  doc, reason = _load_json_capped(path, SIDECAR_MAX_BYTES)
  if not isinstance(doc, dict):
    return _skipped(reason or "late hold sidecar is not an object")  # noqa: F821
  entries = {}
  for day, ts in (doc.get("entries") or {}).items():
    value = _float_or_none(ts)
    if DAY_RE.match(f"{day}.") and value is not None:
      entries[str(day)] = value
  return {"present": True, "entries": entries}


def _restored_tar(daily_dir: str, day: str, st: os.stat_result) -> bool:
  """Return whether a day's open tar carries a live restored-tar marker.

  Mirrors ``archive_space_budget.tar_is_restored`` for a finished restore
  (the marker names the tar's inode) and an intent marker (inode null).

  Args:
    daily_dir (str): Daily archive directory.
    day (str): ``YYYY-MM-DD``.
    st (os.stat_result): The tar's ``stat``.

  Returns:
    bool: True for a restored tar; False without a valid marker.

  Examples:
    >>> _restored_tar("/nonexistent", "2026-01-01", os.stat("/"))
    False
  """
  doc, _reason = _load_json_capped(
    os.path.join(daily_dir, RESTORED_MARKER_SUBDIR, f"{day}.json"),
    SMALL_SIDECAR_MAX_BYTES,
  )
  return isinstance(doc, dict) and doc.get("tar_ino") in (None, st.st_ino)


def _sidecar_entries(path: str) -> list[dict]:
  """Return the ``entries`` list of a capped JSON sidecar.

  Args:
    path (str): Sidecar path.

  Returns:
    list[dict]: Its object entries; empty when absent or unreadable.

  Examples:
    >>> _sidecar_entries("/nonexistent.json")
    []
  """
  doc, _reason = _load_json_capped(path, SIDECAR_MAX_BYTES)
  entries = doc.get("entries") if isinstance(doc, dict) else doc
  return [e for e in entries or [] if isinstance(e, dict)]


def _held_file(path: str, disk_path: str, entry: dict, source: str) -> dict:
  """Build one ``held_files`` row from a dead letter or quarantine entry.

  Args:
    path (str): Raw file the day waits for (its original path).
    disk_path (str): Where the file is now.
    entry (dict): Sidecar entry.
    source (str): ``dead_letter`` or ``quarantine``.

  Returns:
    dict: The row (``facts_schema.json`` ``stuck_days.held_files``).

  Examples:
    >>> _held_file("/a/h/x", "/a/h/x", {"reason": "r"}, "dead_letter")["size"]
  """
  try:
    size = os.stat(disk_path).st_size
  except OSError:
    size = None
  last = _float_or_none(entry.get("recorded_at") or entry.get("quarantined_at"))
  return {
    "path": path,
    "day": _identity_day(path),
    "size": size,
    "source": source,
    "failure_class": str(entry.get("failure_class") or "") or None,
    "reason": str(entry.get("reason") or "")[:200],
    "error_detail": str(entry.get("error_detail") or "")[:500] or None,
    "attempt": _int_or_none(entry.get("attempt")),
    "cycle": _int_or_none(entry.get("cycle")),
    "first_recorded_at": _float_or_none(entry.get("first_recorded_at")) or last,
    "last_recorded_at": last,
  }


def collect_stuck_days(
  archive_dir: str | None,
  daily_dir: str | None,
  reverify_cap: int | None,
  now: float,
  cap: int = JOB_STORE_MAX_BYTES,
) -> dict:
  """Collect what keeps past days from sealing or dropping their tar.

  Args:
    archive_dir (str | None): Archive directory.
    daily_dir (str | None): Daily archive directory.
    reverify_cap (int | None): ``sync_noprogress_escalate_after``.
    now (float): Collection time.
    cap (int): Job store byte cap; past it queued appends are not listed.

  Returns:
    dict: ``open_tars`` (every day with a ``.tar``: seconds since its end,
    restored marker, sealed sibling), ``append_pending`` (days with a live
    ingest or append dead letter or a queued append; ``since`` is the oldest
    dead letter, None for queued work only), ``reverify`` (days with
    ``reverify_cycles`` above 0) with ``reverify_cap``, and ``held_files``
    (retryable dead letters past their first cooldown and restorable
    quarantines, capped); or ``skipped``.

  Examples:
    >>> collect_stuck_days(None, None, None, 0.0)
    {'skipped': 'archive_dir or daily_archive_dir unknown'}
  """
  if not archive_dir or not daily_dir:
    return _skipped("archive_dir or daily_archive_dir unknown")  # noqa: F821
  tars = []
  if os.path.isdir(daily_dir):
    with os.scandir(daily_dir) as it:
      names = {entry.name: entry for entry in it}
    for name, entry in sorted(names.items()):
      day = _day_of(name)
      if day and name == f"{day}.tar":
        tars.append(
          {
            "day": day,
            "ended_s": round(now - _day_end_epoch(day), 3),
            "restored": _restored_tar(daily_dir, day, entry.stat()),
            "sealed": f"{day}.tar.zst" in names,
          }
        )
  pending: dict[str, float | None] = {}
  held = []
  dl_path = os.path.join(archive_dir, QUEUE_DEAD_LETTER_BASENAME)
  for e in _sidecar_entries(dl_path):
    if e.get("kind") not in ("ingest", "append") or e.get("terminal"):
      continue
    path = str(e.get("identity") or "").split("|", 1)[0]
    day = _identity_day(path)
    first = _float_or_none(e.get("first_recorded_at") or e.get("recorded_at"))
    if day and first is not None:
      pending[day] = min(first, pending.get(day) or first)
    if (
      (_int_or_none(e.get("cycle")) or 0) > 1
      and not e.get("space")
      and not e.get("owner_day")
    ):
      held.append(_held_file(path, path, e, "dead_letter"))
  doc, _reason = _load_json_capped(
    os.path.join(archive_dir, JOB_STORE_BASENAME), cap
  )
  lists = (doc.get("lists") or {}) if isinstance(doc, dict) else {}
  for ident in lists.get("append") or []:
    day = _identity_day(ident)
    if day:
      pending.setdefault(day, None)
  for e in _sidecar_entries(os.path.join(archive_dir, UNPARSABLE_BASENAME)):
    klass = str(e.get("failure_class") or "")
    if klass and klass not in QUARANTINE_TERMINAL_CLASSES:
      original = str(e.get("original_path") or "")
      now_at = str(e.get("quarantined_path") or original)
      held.append(_held_file(original, now_at, e, "quarantine"))
  reverify = []
  folder = os.path.join(archive_dir, MANIFEST_SUBDIR)
  for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
    day = _day_of(name)
    if not day or not name.endswith(".json"):
      continue
    with open(os.path.join(folder, name), "rb") as fh:
      head = _REVERIFY_RE.search(fh.read(MANIFEST_FULL_PARSE_MAX_BYTES))
    if head and int(head[1]):
      reverify.append({"day": day, "cycles": int(head[1])})
  rows, truncated = _capped(held)
  return {
    "open_tars": tars,
    "append_pending": [
      {"day": d, "since": since} for d, since in sorted(pending.items())
    ],
    "reverify": reverify,
    "reverify_cap": reverify_cap,
    "held_files": rows,
    "held_files_truncated": truncated,
  }


def collect_statvfs(paths: dict[str, str | None]) -> dict:
  """Return free space of each archive filesystem.

  Args:
    paths (dict[str, str | None]): Label to directory.

  Returns:
    dict: Label to ``path``, ``total_bytes``, ``free_bytes``,
    ``avail_bytes``, ``avail_pct``, ``files_free`` (or ``skipped``).

  Examples:
    >>> collect_statvfs({"x": None})
    {'x': {'skipped': 'path unknown'}}
  """
  out: dict = {}
  for label, path in paths.items():
    if not path:
      out[label] = _skipped("path unknown")  # noqa: F821
      continue
    try:
      sv = os.statvfs(path)
    except OSError as exc:
      out[label] = _skipped(f"statvfs failed: {type(exc).__name__}")  # noqa: F821
      continue
    total = sv.f_blocks * sv.f_frsize
    avail = sv.f_bavail * sv.f_frsize
    out[label] = {
      "path": path,
      "total_bytes": total,
      "free_bytes": sv.f_bfree * sv.f_frsize,
      "avail_bytes": avail,
      "avail_pct": round(100.0 * avail / total, 3) if total else None,
      "files_free": sv.f_favail,
    }
  return out


def _read_text(path: str, limit: int = 65536) -> str | None:
  """Read a small ``/proc`` file as text.

  Args:
    path (str): File path.
    limit (int): Maximum bytes.

  Returns:
    str | None: Contents, or None when unreadable.

  Examples:
    >>> _read_text("/nonexistent-x") is None
    True
  """
  try:
    with open(path, "rb") as fh:
      return fh.read(limit).decode("utf-8", "replace")
  except OSError:
    return None


def _argv(proc_root: str, pid: int) -> list[str]:
  """Return a process's argv from ``cmdline`` (titled processes split).

  ``setproctitle`` rewrites argv into one space-separated string, so a
  single element holding spaces is split on whitespace.

  Args:
    proc_root (str): ``/proc`` or a test fake.
    pid (int): Process id.

  Returns:
    list[str]: Arguments (empty for kernel threads or unreadable).

  Examples:
    >>> _argv("/nonexistent-proc", 1)
    []
  """
  raw = _read_text(os.path.join(proc_root, str(pid), "cmdline"))
  if not raw:
    return []
  parts = [p for p in raw.split("\0") if p]
  if len(parts) == 1 and " " in parts[0]:
    parts = parts[0].split()
  return parts


def _stat_fields(proc_root: str, pid: int) -> tuple[int | None, int | None]:
  """Return ``(ppid, starttime_ticks)`` from ``/proc/<pid>/stat``.

  Args:
    proc_root (str): ``/proc`` or a test fake.
    pid (int): Process id.

  Returns:
    tuple[int | None, int | None]: Parent pid and start ticks since boot.

  Examples:
    >>> _stat_fields("/nonexistent-proc", 1)
    (None, None)
  """
  raw = _read_text(os.path.join(proc_root, str(pid), "stat"))
  if not raw or ")" not in raw:
    return None, None
  fields = raw[raw.rindex(")") + 2 :].split()
  try:
    return int(fields[1]), int(fields[19])
  except IndexError, ValueError:
    return None, None


def _boot_time(proc_root: str) -> float | None:
  """Return the kernel boot time (``btime``) from ``/proc/stat``.

  Args:
    proc_root (str): ``/proc`` or a test fake.

  Returns:
    float | None: Unix seconds, or None.

  Examples:
    >>> _boot_time("/nonexistent-proc") is None
    True
  """
  raw = _read_text(os.path.join(proc_root, "stat"), 1 << 20) or ""
  for line in raw.splitlines():
    if line.startswith("btime "):
      try:
        return float(line.split()[1])
      except IndexError, ValueError:
        return None
  return None


def _flock_holders(proc_root: str, lock_path: str | None) -> list[int]:
  """Return pids holding a ``FLOCK`` on ``lock_path`` (from ``/proc/locks``).

  Args:
    proc_root (str): ``/proc`` or a test fake.
    lock_path (str | None): Orchestrator lock sidecar.

  Returns:
    list[int]: Holder pids (empty when the file or lock is absent).

  Examples:
    >>> _flock_holders("/nonexistent-proc", None)
    []
  """
  if not lock_path:
    return []
  try:
    st = os.stat(lock_path)
  except OSError:
    return []
  want = (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
  holders = []
  locks = _read_text(os.path.join(proc_root, "locks"), 1 << 20) or ""
  for line in locks.splitlines():
    fields = line.split()
    # ``N: FLOCK ADVISORY WRITE <pid> <maj>:<min>:<ino> 0 EOF``; blocked
    # waiters carry a ``->`` marker and hold nothing.
    if len(fields) < 6 or fields[1] != "FLOCK" or "->" in fields:
      continue
    try:
      major, minor, ino = fields[5].split(":")
      if (int(major, 16), int(minor, 16), int(ino)) == want:
        holders.append(int(fields[4]))
    except ValueError:
      continue
  return sorted(set(holders))


def _sync_role(argv: list[str]) -> str | None:
  """Classify a sync_timedb process from its argv, or None when not one.

  Titled processes read ``sync_timedb.py [main]`` or
  ``sync_timedb.py [worker:<pool>]``; an untitled interpreter running the
  script (or ``-m hpcperfstats.dbload.sync_timedb``) is ``untitled``; the
  supervisord ``bash -lc 'sleep 20; exec ... sync_timedb.py'`` launcher is
  ``launcher``.

  Args:
    argv (list[str]): Process argv.

  Returns:
    str | None: Role, or None.

  Examples:
    >>> _sync_role(["sync_timedb.py", "[main]"])
    'main'
    >>> _sync_role(["grep", "sync_timedb"]) is None
    True
  """
  if not argv:
    return None
  names = [os.path.basename(a.strip("'\";")) for a in argv]
  if names[0] == "sync_timedb.py":
    if len(argv) > 1 and argv[1].startswith("[") and argv[1].endswith("]"):
      return argv[1][1:-1]
    return "untitled"
  hit = "sync_timedb.py" in names or "hpcperfstats.dbload.sync_timedb" in argv
  if not hit:
    return None
  if names[0] in ("bash", "sh", "dash"):
    return "launcher"
  if names[0].startswith("python"):
    return "untitled"
  return None


def _zstd_row(pid: int, ppid: int | None, argv: list[str]) -> dict | None:
  """Parse one ``zstd`` command line into a census row.

  Args:
    pid (int): Process id.
    ppid (int | None): Parent pid.
    argv (list[str]): Process argv.

  A resumed restore (``bash -c <pipeline> restore-resume ...``, Group 5 of
  ``zstd_cli``) is a restore row too: its zstd child writes to a pipe, so
  only the bash command line names the output.

  Returns:
    dict | None: ``pid``, ``ppid``, ``mode`` (decompress|compress),
    ``output``, ``inputs``, ``restore`` (decompress into
    ``*.decomp.tmp``), ``day``; None when not zstd or the resume pipeline.

  Examples:
    >>> _zstd_row(
    ...   5,
    ...   1,
    ...   [
    ...     "zstd",
    ...     "-d",
    ...     "-o",
    ...     "/d/2026-11-01.tar.decomp.tmp",
    ...     "/d/2026-11-01.tar.zst",
    ...   ],
    ... )["day"]
    '2026-11-01'
  """
  if (
    len(argv) >= 6
    and os.path.basename(argv[0]) in ("bash", "sh")
    and argv[1] == "-c"
    and argv[3] == RESUME_PIPELINE_LABEL
  ):
    # A resumed restore: bash runs ``zstd -dc SRC | dd ... of=OUT``, with
    # SRC, the skip offset and OUT as its last three arguments.
    return {
      "pid": pid,
      "ppid": ppid,
      "mode": "decompress",
      "output": argv[-1],
      "inputs": [argv[-3]],
      "restore": argv[-1].endswith(DECOMP_TMP_SUFFIX),
      "day": _day_of(os.path.basename(argv[-1])),
    }
  if not argv or os.path.basename(argv[0]) not in ("zstd", "zstdmt", "unzstd"):
    return None
  decompress = os.path.basename(argv[0]) == "unzstd"
  output = None
  inputs = []
  skip_next = False
  for i, arg in enumerate(argv[1:], start=1):
    if skip_next:
      skip_next = False
      continue
    if arg in ("-d", "--decompress", "--uncompress"):
      decompress = True
    elif arg == "-o":
      output = argv[i + 1] if i + 1 < len(argv) else None
      skip_next = True
    elif arg.startswith("--output="):
      output = arg.split("=", 1)[1]
    elif arg.startswith("-") and len(arg) > 1:
      # Bundled short flags such as ``-dfq``.
      if arg[1:].isalpha() and "d" in arg[1:]:
        decompress = True
    else:
      inputs.append(arg)
  restore = bool(decompress and output and output.endswith(DECOMP_TMP_SUFFIX))
  day = _day_of(os.path.basename(output)) if output else None
  return {
    "pid": pid,
    "ppid": ppid,
    "mode": "decompress" if decompress else "compress",
    "output": output,
    "inputs": inputs[:4],
    "restore": restore,
    "day": day,
  }


def collect_processes(
  proc_root: str, archive_dir: str | None, own_pid: int
) -> tuple[dict, dict]:
  """Census sync_timedb and zstd processes from ``/proc/*/cmdline``.

  The collector's own process is excluded.

  Args:
    proc_root (str): ``/proc`` or a test fake.
    archive_dir (str | None): Archive directory (orchestrator flock owner).
    own_pid (int): This process's pid.

  Returns:
    tuple[dict, dict]: ``processes`` section (``own_pid``,
    ``boot_time``, ``flock_holders``, ``sync_timedb`` rows, ``mains``,
    ``workers``; ``mains`` counts non-``--jid`` main or untitled rows whose
    parent is not one of them) and ``zstd_restores`` section (``processes`` rows,
    ``restores_by_day``).

  Examples:
    >>> collect_processes("/nonexistent-proc", None, 1)[0]["mains"]
    0
  """
  btime = _boot_time(proc_root)
  try:
    hz = os.sysconf("SC_CLK_TCK")
  except OSError, ValueError:
    hz = 100
  lock_path = (
    os.path.join(archive_dir, ORCHESTRATOR_LOCK_BASENAME)
    if archive_dir
    else None
  )
  holders = _flock_holders(proc_root, lock_path)
  rows = []
  zstd_rows = []
  try:
    pids = sorted(int(n) for n in os.listdir(proc_root) if n.isdigit())
  except OSError:
    pids = []
  for pid in pids:
    if pid == own_pid:
      continue
    argv = _argv(proc_root, pid)
    if not argv:
      continue
    role = _sync_role(argv)
    zrow = None if role else _zstd_row(pid, None, argv)
    if role is None and zrow is None:
      continue
    ppid, ticks = _stat_fields(proc_root, pid)
    if zrow is not None:
      zrow["ppid"] = ppid
      zstd_rows.append(zrow)
      continue
    start = None
    if btime is not None and ticks is not None and hz:
      start = round(btime + ticks / hz, 3)
    try:
      exe = os.readlink(os.path.join(proc_root, str(pid), "exe"))
    except OSError:
      exe = None
    rows.append(
      {
        "pid": pid,
        "ppid": ppid,
        "role": role,
        "exe": exe,
        "start_unix": start,
        "jid_run": "--jid" in argv,
        "holds_flock": pid in holders,
        "cmdline": " ".join(argv)[:CMDLINE_MAX_CHARS],
      }
    )
  candidates = [
    r for r in rows if r["role"] in ("main", "untitled") and not r["jid_run"]
  ]
  # A forked helper (multiprocessing Manager) inherits the parent's
  # ``[main]`` title; a main whose parent is another main is not one.
  main_pids = {r["pid"] for r in candidates}
  mains = [r for r in candidates if r["ppid"] not in main_pids]
  by_day: dict[str, int] = {}
  for z in zstd_rows:
    if z["restore"] and z["day"]:
      by_day[z["day"]] = by_day.get(z["day"], 0) + 1
  processes = {
    "own_pid": own_pid,
    "boot_time": btime,
    "flock_holders": holders,
    "sync_timedb": rows,
    "mains": len(mains),
    "workers": sum(1 for r in rows if str(r["role"]).startswith("worker")),
  }
  return processes, {"processes": zstd_rows, "restores_by_day": by_day}


def build_parser() -> argparse.ArgumentParser:
  """Return the collector's argument parser.

  Returns:
    argparse.ArgumentParser: Parser for ``collect(argv)``.

  Examples:
    >>> build_parser().parse_args([]).proc_root
    '/proc'
  """
  p = argparse.ArgumentParser(
    prog="collect_facts.py", description=__doc__.split("\n")[0]
  )
  p.add_argument("--archive-dir", default=None)
  p.add_argument("--daily-archive-dir", default=None)
  p.add_argument("--job-store-max-bytes", type=int, default=JOB_STORE_MAX_BYTES)
  p.add_argument("--proc-root", default="/proc")
  p.add_argument("--now", type=float, default=None, help=argparse.SUPPRESS)
  return p


def collect(argv: list[str] | None = None) -> dict:
  """Build the facts document.

  Args:
    argv (list[str] | None): CLI arguments (``sys.argv[1:]`` when None).

  Returns:
    dict: The facts document (``facts_schema.json``).

  Examples:
    >>> collect(
    ...   [
    ...     "--archive-dir",
    ...     "/nonexistent-a",
    ...     "--daily-archive-dir",
    ...     "/nonexistent-d",
    ...   ]
    ... )["schema_version"]
    1
  """
  args = build_parser().parse_args(argv)
  now = args.now if args.now is not None else time.time()
  col = _Collector()  # noqa: F821
  paths = resolve_paths(args, col)
  archive = paths["archive_dir"]
  daily = paths["daily_archive_dir"]
  daily_archive = col.guard(
    "daily_archive",
    collect_daily_archive,
    daily,
    archive,
    paths["scratch_max_idle_h"],
  )
  zst_days = daily_archive.get("zst_days") or []
  census = col.guard(
    "processes", collect_processes, args.proc_root, archive, os.getpid()
  )
  if isinstance(census, tuple):
    processes, zstd = census
  else:
    processes, zstd = census, census
  return {
    "schema_version": SCHEMA_VERSION,
    "collected_at": now,
    "collector_pid": os.getpid(),
    "archive_dir": archive,
    "daily_archive_dir": daily,
    "config": paths["config"],
    "sidecars": col.guard("sidecars", collect_sidecars, archive, daily),
    "last_exit": col.guard("last_exit", collect_last_exit, archive),
    "persistence": col.guard("persistence", collect_persistence, archive),
    "job_store": col.guard(
      "job_store", collect_job_store, archive, args.job_store_max_bytes, now
    ),
    "dead_letters": col.guard(
      "dead_letters", collect_dead_letters, archive, now
    ),
    "seal_wait": col.guard(
      "seal_wait",
      collect_seal_wait,
      archive,
      daily,
      paths["config"]["seal_quiet_h"],
      args.job_store_max_bytes,
      now,
    ),
    "manifests": col.guard("manifests", collect_manifests, archive),
    "members_shards": col.guard(
      "members_shards", collect_members_shards, archive
    ),
    "integrity": col.guard("integrity", collect_integrity, daily, zst_days),
    "daily_archive": daily_archive,
    "sealed_day_raw": col.guard(
      "sealed_day_raw",
      collect_sealed_day_raw,
      archive,
      daily,
      daily_archive,
      paths["timezone"],
      paths["host_name_ext"],
    ),
    "late_hold": col.guard("late_hold", collect_late_hold, archive),
    "stuck_days": col.guard(
      "stuck_days",
      collect_stuck_days,
      archive,
      daily,
      paths["reverify_cap"],
      now,
      args.job_store_max_bytes,
    ),
    "statvfs": col.guard(
      "statvfs",
      collect_statvfs,
      {"archive_dir": archive, "daily_archive_dir": daily},
    ),
    "processes": processes,
    "zstd_restores": zstd,
    "errors": col.errors,
  }


def main(argv: list[str] | None = None) -> int:
  """Print the facts document as one JSON line on stdout.

  Args:
    argv (list[str] | None): CLI arguments.

  Returns:
    int: 0 (section failures are data, listed in ``errors``).

  Examples:
    >>> main(
    ...   ["--archive-dir", "/x", "--daily-archive-dir", "/y"]
    ... )  # doctest: +SKIP
    0
  """
  doc = collect(argv)
  sys.stdout.write(json.dumps(doc, sort_keys=True, default=str) + "\n")
  sys.stdout.flush()
  return 0


if __name__ == "__main__":
  sys.exit(main())

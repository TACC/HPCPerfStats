"""Read-only listend facts collector, streamed into the pipeline container.

The deploy smoke wrapper runs this file, after
``tests/smoke_core/collector_base.py`` and ``tests/smoke_core/readonly_db.py``
(``facts_bundle listend`` in ``tests/lib/deploy_smoke_common.sh``), as one
stdin program inside the running pipeline container (it needs the
``hpcperfstats`` data volume and the Valkey socket mount)::

  facts_bundle listend | podman exec -i -u hpcperfstats <pipeline> python3 -I -

``_Collector``, ``SectionSkipped`` and ``read_capped_json`` come from
``collector_base.py``, ``ReadOnlySession`` / ``ReadOnlyError`` /
``QueryError`` from ``readonly_db.py``; their docstrings state the
concatenation contract this file obeys.

``-I`` drops ``PYTHONPATH`` and the script directory from ``sys.path``, so
the only project code reachable is the installed ``hpcperfstats`` package.
Every section but ``live_db_complete`` and ``sentinel_summary`` imports only ``conf_parser``
(stdlib-only, no Django) for ``archive_dir``, ``[CACHE] valkey_location``
and ``listend_db_ingest_enabled``; Valkey is read with raw RESP over its
unix socket (no client library).

Sections:

- ``archive``: ``{archive_dir}/<host>/current`` size and mtime census
  (``lstat`` only, capped at a host, ``stat`` and time budget), an age
  histogram of the ``current`` mtimes, and the digit-named (rotated)
  segment count of the newest hosts.
- ``last_exit``: ``{archive_dir}/.listend_last_exit.json`` verbatim plus the
  ``LastExitSidecar.classify`` grade (mirrored here, not imported, so the
  collector also runs against images without that module).
- ``valkey``: per-prefix key counts and age histograms of ``recent_host:``,
  ``ingest_rotation:v1:`` and ``monitor_identity:`` keys by bounded ``SCAN``;
  the age is the stored epoch of ``recent_host`` (``GETRANGE``, byte-capped)
  and ``RECENT_HOST_TTL_SECONDS - TTL`` for the other two (listend rewrites
  their TTL on every write). A ``valkey://`` / ``valkeys://`` location makes
  the section ``{"skipped": "valkey location is not a unix socket"}``.
- ``current_vs_recent_host``: hosts whose ``current`` is fresh while their
  ``recent_host`` key is missing or lags.
- ``live_db_complete`` (live DB ingest only): for the newest closed raw
  segment of up to ``LIVE_COMPLETE_HOSTS`` hosts written after listend
  started, the ``(type, event, dev)`` keys the archived-file ingest would
  write for a few sample seconds, against the ``host_data`` rows of that
  (host, second). It parses with ``sync_timedb_parsing`` (pandas) and
  queries through ``ReadOnlySession`` (Django), both imported only when
  live DB ingest is on and a segment was found. It never writes: the
  parse's side-table mark writes are switched off (``expected_sample_keys``)
  and the session is proved read-only before every query.
- ``sentinel_summary``: for the ``SENTINEL_HOSTS`` freshest hosts of the
  archive census, the ``host_data`` series that hold the monitor 3.1-5
  sentinel codes -13 (``PMU_CONTENDED``) or -14 (``ROTATED_OUT``) in the
  literal window ``[now - SENTINEL_LAG_S - SENTINEL_WINDOW_S,
  now - SENTINEL_LAG_S)``, against the ``host_sentinel_summary`` runs that
  overlap it (one statement per host and table). Ingest persists a flush's
  runs before it writes that flush's rows, and a failed run merge only logs
  ERROR, so a series with rows and no run is a lost summary.
- ``repeat_headers``: sample header lines (time, jid, host) that occur more
  than once in the last ``REPEAT_TAIL_BYTES`` of the live ``current`` of up
  to ``REPEAT_HOSTS`` hosts, for samples taken after listend started (the
  duplicate guard does not outlive the process).

It writes nothing (no file, no Valkey write command) and signals nothing.
Output: one JSON document on stdout, shaped as ``facts_schema.json``
documents. Any section may be ``{"skipped": "<reason>"}``; per-section
failures are listed in ``errors`` and never abort the run.

Worst-case output size: about 57 KiB. The last-exit record is capped at
``LAST_EXIT_MAX_BYTES``; the lists are capped at ``NEWEST_HOSTS_N`` and
``LIST_CAP`` rows of at most one 255-byte host name each (the sentinel
lists at ``SENTINEL_HOSTS`` and ``SENTINEL_MISSING_CAP``); histograms and
counters are fixed-size; ``errors`` holds at most one 500-character entry
per distinct failure of the seven sections.

Path and location resolution: ``--archive-dir`` / ``--valkey-location``,
then ``HPC_LISTEND_SMOKE_ARCHIVE_DIR`` / ``HPC_LISTEND_SMOKE_VALKEY_LOCATION``
(tests), then the ``conf_parser`` getters.

Attributes:
  SCHEMA_VERSION (int): ``schema_version`` of the emitted document.
  ENV_ARCHIVE_DIR (str): Environment override for ``archive_dir``.
  ENV_VALKEY_LOCATION (str): Environment override for ``valkey_location``.
  DEFAULT_VALKEY_LOCATION (str): ``[CACHE] valkey_location`` registry
    default (the compose stack's shared socket).
  LAST_EXIT_BASENAME (str): listend last-exit record basename.
  LAST_EXIT_MAX_BYTES (int): Byte cap of the last-exit record.
  LAST_EXIT_READABLE_SCHEMA_VERSIONS (tuple[int, ...]): Record versions
    ``daemon_last_exit`` readers accept.
  LAST_EXIT_STATES (tuple[str, ...]): Valid record ``state`` values.
  LISTEND_EXIT_REASONS (tuple[str, ...]): ``reason`` values of listend's
    ``LISTEND_LAST_EXIT`` sidecar.
  ARCHIVE_HOST_BUDGET (int): Host directories visited per run (the largest
    site, hpcperfstats01, had 2159 host dirs).
  ARCHIVE_STAT_BUDGET (int): ``lstat`` calls on ``current`` files per run
    (one per visited host).
  ARCHIVE_TIME_BUDGET_S (float): Wall-clock budget of the archive census.
  NEWEST_HOSTS_N (int): Newest hosts whose digit segments are counted.
  SEGMENT_SCAN_MAX_ENTRIES (int): Directory entries read per newest host.
  AGE_BUCKETS_S (tuple[int, ...]): Upper bounds of the age histogram
    buckets (the 60 s census, the 600 s idle line, the 22-minute
    ``recent_host`` age the calibration sampled, the 6 h monitor rotation, a day,
    the 7-day key TTL).
  VALKEY_PREFIXES (dict[str, str]): Section key to Valkey key prefix, as
    written by ``listend.py``, ``lib/ingest_rotation.py`` and
    ``lib/monitor_identity.py``.
  VALKEY_SCAN_COUNT (int): ``SCAN ... COUNT`` hint.
  VALKEY_KEY_BUDGET (int): Keys read per prefix (hpcperfstats01 had 2128
    ``recent_host`` keys).
  VALKEY_SCAN_CALL_BUDGET (int): ``SCAN`` calls per prefix.
  VALKEY_TIME_BUDGET_S (float): Wall-clock budget of the Valkey section.
  VALKEY_SOCKET_TIMEOUT_S (float): Connect and per-read socket timeout.
  VALKEY_VALUE_MAX_BYTES (int): Bytes of a ``recent_host`` value read
    (``GETRANGE 0 N-1``).
  VALKEY_LINE_MAX_BYTES (int): Longest RESP header line accepted.
  VALKEY_BULK_MAX_BYTES (int): Longest RESP bulk string accepted.
  RECENT_HOST_TTL_SECONDS (int): listend's key TTL (mirrors
    ``listend.RECENT_HOST_TTL_SECONDS``).
  JOIN_FRESH_CURRENT_S (int): A ``current`` modified within this many
    seconds counts as fresh (sampled ``recent_host`` ages were 0-22 min).
  JOIN_SLACK_S (int): Allowed lag of ``recent_host`` behind ``current``
    (the queued Valkey writer is asynchronous).
  LIST_CAP (int): Longest sample list per section.
  READ_ONLY_COMMANDS (frozenset[str]): The only Valkey commands sent.
  DIGIT_NAME_RE (re.Pattern[str]): A rotated (digit-epoch) segment name.
  LIVE_COMPLETE_HOSTS (int): Hosts (one live segment each) the
    ``live_db_complete`` section samples.
  LIVE_COMPLETE_SAMPLES_PER_HOST (int): Sample seconds checked per segment
    besides its first one, spread across the file.
  LIVE_COMPLETE_MAX_FILE_BYTES (int): Largest segment parsed (a larger one
    is skipped and counted as ``oversize``).
  LIVE_COMPLETE_MIN_AGE_S (float): A sample younger than this is not
    checked (listend flushes within ``listend_db_ingest_flush_hold_s``).
  LIVE_COMPLETE_START_SLACK_S (float): A segment's name epoch must be this
    far past listend's start, so every sample in it reached the live path
    (allows node clock skew).
  LIVE_COMPLETE_TIME_BUDGET_S (float): Wall-clock budget of the segment
    walk and parses.
  DB_STATEMENT_TIMEOUT_MS (int): Read-only session ``statement_timeout``
    (``live_db_complete`` and ``sentinel_summary``).
  LIVE_COMPLETE_ROW_LIMIT (int): ``LIMIT`` of one host-second query; a
    result this long is reported as ``db_error=row_limit``.
  LIVE_COMPLETE_MISSING_CAP (int): Missing keys listed per sample.
  LIVE_COMPLETE_SQL (str): Keys of one (host, unix second) in
    ``host_data``.
  SENTINEL_CODES (tuple[int, ...]): Monitor 3.1-5 codes the section reads
    (``PMU_CONTENDED``, ``ROTATED_OUT`` in ``hpcperfstats.lib.monitor_sentinel``).
  SENTINEL_HOSTS (int): Freshest archive hosts sampled.
  SENTINEL_WINDOW_S (float): Window length (several self-rotation turns
    and a monitor send interval).
  SENTINEL_LAG_S (float): Window end before ``now``, so listend has
    flushed the samples (``listend_db_ingest_flush_hold_s``).
  SENTINEL_ROW_LIMIT (int): ``LIMIT`` of one per-host statement.
  SENTINEL_MISSING_CAP (int): Series without a run listed.
  SENTINEL_ROWS_SQL (str): -13 / -14 series of one host in ``host_data``.
  SENTINEL_RUNS_SQL (str): -13 / -14 series of one host with a
    ``host_sentinel_summary`` run overlapping the window.
  REPEAT_HOSTS (int): Freshest archive hosts whose ``current`` is read.
  REPEAT_TAIL_BYTES (int): Bytes read from the end of each ``current``.
  REPEAT_CAP (int): Repeated headers listed.
  SAMPLE_HEADER_RE (re.Pattern[bytes]): A sample header line.
"""

import argparse
import contextlib
import json
import os
import re
import socket
import stat
import sys
import time
import urllib.parse
from typing import Any

SCHEMA_VERSION = 1
ENV_ARCHIVE_DIR = "HPC_LISTEND_SMOKE_ARCHIVE_DIR"
ENV_VALKEY_LOCATION = "HPC_LISTEND_SMOKE_VALKEY_LOCATION"
DEFAULT_VALKEY_LOCATION = "unix:///run/valkey/valkey.sock?db=1"

LAST_EXIT_BASENAME = ".listend_last_exit.json"
LAST_EXIT_MAX_BYTES = 16 * 1024
LAST_EXIT_READABLE_SCHEMA_VERSIONS = (1, 2, 3, 4)
LAST_EXIT_STATES = ("running", "stopping", "exited")
LISTEND_EXIT_REASONS = ("shutdown", "interrupted", "error")

ARCHIVE_HOST_BUDGET = 5000
ARCHIVE_STAT_BUDGET = 5000
ARCHIVE_TIME_BUDGET_S = 20.0
NEWEST_HOSTS_N = 20
SEGMENT_SCAN_MAX_ENTRIES = 5000
AGE_BUCKETS_S = (120, 600, 1800, 3600, 21600, 86400, 604800)

VALKEY_PREFIXES: dict[str, str] = {
  "recent_host": "recent_host:",
  "ingest_rotation": "ingest_rotation:v1:",
  "monitor_identity": "monitor_identity:",
}
VALKEY_SCAN_COUNT = 1000
VALKEY_KEY_BUDGET = 10000
VALKEY_SCAN_CALL_BUDGET = 1000
VALKEY_TIME_BUDGET_S = 20.0
VALKEY_SOCKET_TIMEOUT_S = 5.0
VALKEY_VALUE_MAX_BYTES = 32
VALKEY_LINE_MAX_BYTES = 64 * 1024
VALKEY_BULK_MAX_BYTES = 64 * 1024
RECENT_HOST_TTL_SECONDS = 7 * 24 * 60 * 60

JOIN_FRESH_CURRENT_S = 1800
JOIN_SLACK_S = 600
LIST_CAP = 50

READ_ONLY_COMMANDS = frozenset({"AUTH", "SELECT", "SCAN", "TTL", "GETRANGE"})
DIGIT_NAME_RE = re.compile(r"^[0-9]+$")

REPEAT_HOSTS = 32
REPEAT_TAIL_BYTES = 8 * 1024 * 1024
REPEAT_CAP = 10
SAMPLE_HEADER_RE = re.compile(rb"^(\d{9,}(?:\.\d+)?) \S+ \S+$", re.MULTILINE)

LIVE_COMPLETE_HOSTS = 8
LIVE_COMPLETE_SAMPLES_PER_HOST = 3
LIVE_COMPLETE_MAX_FILE_BYTES = 64 * 1024 * 1024
LIVE_COMPLETE_MIN_AGE_S = 300.0
LIVE_COMPLETE_START_SLACK_S = 60.0
LIVE_COMPLETE_TIME_BUDGET_S = 180.0
DB_STATEMENT_TIMEOUT_MS = 15_000
LIVE_COMPLETE_ROW_LIMIT = 20_000
LIVE_COMPLETE_MISSING_CAP = 8
LIVE_COMPLETE_SQL = (
  "SELECT type, event, COALESCE(dev, '') AS dev FROM host_data"
  " WHERE host = %(host)s AND time >= %(lo)s AND time < %(hi)s"
  " LIMIT %(limit)s"
)

SENTINEL_CODES = (-13, -14)
SENTINEL_HOSTS = 8
SENTINEL_WINDOW_S = 3600.0
SENTINEL_LAG_S = 600.0
SENTINEL_ROW_LIMIT = 5000
SENTINEL_MISSING_CAP = 20
SENTINEL_ROWS_SQL = (
  "SELECT type, event, COALESCE(dev, '') AS dev, value::int AS code,"
  " count(*) AS n, min(time) AS first, max(time) AS last FROM host_data"
  " WHERE host = %(host)s AND time >= %(lo)s AND time < %(hi)s"
  " AND value IN (-13, -14) GROUP BY 1, 2, 3, 4 LIMIT %(limit)s"
)
SENTINEL_RUNS_SQL = (
  "SELECT type, event, dev, code FROM host_sentinel_summary"
  " WHERE host = %(host)s AND code IN (-13, -14)"
  " AND start_time < %(hi)s AND end_time >= %(lo)s"
  " GROUP BY 1, 2, 3, 4 LIMIT %(limit)s"
)


def _age_histogram(ages: list[float]) -> dict:
  """Bucket ages in seconds by ``AGE_BUCKETS_S``.

  Args:
    ages (list[float]): Ages in seconds; negative ages (clock skew, a
      future mtime) count as ``future``.

  Returns:
    dict: ``n``, ``min_s``, ``max_s``, ``future`` and ``buckets`` (label
    ``le_<s>`` or ``gt_<last>`` to count).

  Examples:
    >>> h = _age_histogram([5.0, 700.0, -1.0])
    >>> h["n"], h["future"], h["buckets"]["le_120"], h["buckets"]["le_1800"]
    (3, 1, 1, 1)
  """
  labels = [f"le_{b}" for b in AGE_BUCKETS_S] + [f"gt_{AGE_BUCKETS_S[-1]}"]
  buckets = dict.fromkeys(labels, 0)
  future = 0
  for age in ages:
    if age < 0:
      future += 1
      continue
    idx = next(
      (i for i, b in enumerate(AGE_BUCKETS_S) if age <= b), len(AGE_BUCKETS_S)
    )
    buckets[labels[idx]] += 1
  return {
    "n": len(ages),
    "min_s": round(min(ages), 3) if ages else None,
    "max_s": round(max(ages), 3) if ages else None,
    "future": future,
    "buckets": buckets,
  }


def resolve_config(args: argparse.Namespace, col: _Collector) -> dict:  # noqa: F821
  """Resolve ``archive_dir`` and the Valkey location.

  Args:
    args (argparse.Namespace): Parsed CLI options.
    col (_Collector): Error sink.

  Returns:
    dict: ``archive_dir`` (str | None), ``valkey_location`` (str, never
    emitted: it may hold a password) and ``source`` (``cli_or_env`` when
    both came from the CLI or environment, else ``conf_parser``).

  Examples:
    >>> ns = argparse.Namespace(archive_dir="/a", valkey_location="unix:///s")
    >>> resolve_config(ns, _Collector())["archive_dir"]
    '/a'
  """
  archive = args.archive_dir or os.environ.get(ENV_ARCHIVE_DIR) or None
  location = args.valkey_location or os.environ.get(ENV_VALKEY_LOCATION)
  location = location or None
  source = "cli_or_env" if archive and location else "conf_parser"
  if not (archive and location):
    try:
      from hpcperfstats.dbload.lib import conf_parser as cfg
    except Exception as exc:
      col.note("config", exc)
      cfg = None
    for name, getter in (
      ("archive", "get_archive_dir_path"),
      ("location", "get_valkey_location"),
    ):
      if cfg is None or (archive if name == "archive" else location):
        continue
      try:
        value = str(getattr(cfg, getter)() or "") or None
      except Exception as exc:
        col.note("config", exc)
        continue
      if name == "archive":
        archive = value
      else:
        location = value
  return {
    "archive_dir": os.path.normpath(archive) if archive else None,
    "valkey_location": location or DEFAULT_VALKEY_LOCATION,
    "source": source,
  }


def _host_rows(archive_dir: str, budgets: dict, now: float) -> dict:
  """Walk host directories and ``lstat`` each ``current`` within budget.

  Args:
    archive_dir (str): Archive directory.
    budgets (dict): ``hosts``, ``stats`` (int) and ``time_s`` (float).
    now (float): Reference time (unix seconds).

  Returns:
    dict: Counters, ``ages`` (host to ``current`` age) and ``rows``
    (``(mtime, host, size)`` per present ``current``).

  Raises:
    OSError: When ``archive_dir`` cannot be listed.

  Examples:
    >>> _host_rows("/nonexistent-x", {}, 0.0)  # doctest: +SKIP
  """
  out = {
    "hosts": 0,
    "hosts_truncated": False,
    "stat_calls": 0,
    "stat_truncated": False,
    "time_truncated": False,
    "short_name_hosts": 0,
    "current_present": 0,
    "current_absent": 0,
    "current_not_regular": 0,
    "stat_errors": 0,
    "zero_size": 0,
    "size_total_bytes": 0,
    "size_max_bytes": 0,
    "ages": {},
    "rows": [],
  }
  deadline = time.monotonic() + budgets["time_s"]
  with os.scandir(archive_dir) as it:
    for entry in it:
      if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
        continue
      if out["hosts"] >= budgets["hosts"]:
        out["hosts_truncated"] = True
        break
      if out["stat_calls"] >= budgets["stats"]:
        out["stat_truncated"] = True
        break
      if time.monotonic() > deadline:
        out["time_truncated"] = True
        break
      out["hosts"] += 1
      out["short_name_hosts"] += "." not in entry.name
      out["stat_calls"] += 1
      try:
        st = os.lstat(os.path.join(entry.path, "current"))
      except FileNotFoundError:
        out["current_absent"] += 1
        continue
      except OSError:
        out["stat_errors"] += 1
        continue
      if not stat.S_ISREG(st.st_mode):
        out["current_not_regular"] += 1
        continue
      size = int(st.st_size)
      out["current_present"] += 1
      out["zero_size"] += size == 0
      out["size_total_bytes"] += size
      out["size_max_bytes"] = max(out["size_max_bytes"], size)
      out["ages"][entry.name] = now - st.st_mtime
      out["rows"].append((float(st.st_mtime), entry.name, size))
  return out


def _digit_segments(host_dir: str) -> tuple[int, bool]:
  """Count digit-named (rotated) segments in one host directory.

  Args:
    host_dir (str): ``{archive_dir}/<host>``.

  Returns:
    tuple[int, bool]: Count, and whether ``SEGMENT_SCAN_MAX_ENTRIES`` cut
    the listing short.

  Examples:
    >>> _digit_segments("/nonexistent-x")
    (0, False)
  """
  n = seen = 0
  try:
    with os.scandir(host_dir) as it:
      for entry in it:
        seen += 1
        if seen > SEGMENT_SCAN_MAX_ENTRIES:
          return n, True
        n += bool(DIGIT_NAME_RE.match(entry.name))
  except OSError:
    pass
  return n, False


def collect_archive(
  archive_dir: str | None, budgets: dict, now: float
) -> tuple[dict, dict[str, float]]:
  """Census of ``{archive_dir}/<host>/current`` within the budgets.

  Args:
    archive_dir (str | None): Archive directory.
    budgets (dict): ``hosts``, ``stats`` (int) and ``time_s`` (float).
    now (float): Reference time (unix seconds).

  Returns:
    tuple[dict, dict[str, float]]: The ``archive`` section, and host to
    ``current`` age in seconds (for the ``recent_host`` comparison).

  Examples:
    >>> collect_archive(None, {}, 0.0)[0]
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return {"skipped": "archive_dir unknown"}, {}
  if not os.path.isdir(archive_dir):
    return {"skipped": "archive_dir absent"}, {}
  raw = _host_rows(archive_dir, budgets, now)
  ages, rows = raw.pop("ages"), raw.pop("rows")
  rows.sort(reverse=True)
  newest = []
  for mtime, host, size in rows[:NEWEST_HOSTS_N]:
    count, cut = _digit_segments(os.path.join(archive_dir, host))
    newest.append(
      {
        "host": host,
        "current_age_s": round(now - mtime, 3),
        "size": size,
        "digit_segments": count,
        "segments_truncated": cut,
      }
    )
  raw.update(
    newest_mtime=rows[0][0] if rows else None,
    oldest_mtime=rows[-1][0] if rows else None,
    age_histogram=_age_histogram(list(ages.values())),
    newest_hosts=newest,
  )
  return raw, ages


def classify_last_exit(record: Any) -> dict:
  """Grade a last-exit record as ``LastExitSidecar.classify`` does.

  Args:
    record (Any): Decoded record, or None.

  Returns:
    dict: ``previous_exit`` (``clean``, ``drain_killed``, ``crashed`` or
    ``none``), ``exit_code``, ``exit_reason`` and ``drain_s`` (None unless
    ``clean`` and valid).

  Examples:
    >>> classify_last_exit({"schema_version": 3, "state": "running"})
    ... # doctest: +NORMALIZE_WHITESPACE
    {'previous_exit': 'crashed', 'exit_code': None, 'exit_reason': None,
     'drain_s': None}
  """
  out = {
    "previous_exit": "none",
    "exit_code": None,
    "exit_reason": None,
    "drain_s": None,
  }
  if not (
    isinstance(record, dict)
    and record.get("schema_version") in LAST_EXIT_READABLE_SCHEMA_VERSIONS
    and record.get("state") in LAST_EXIT_STATES
  ):
    return out
  state = record["state"]
  if state != "exited":
    out["previous_exit"] = "crashed" if state == "running" else "drain_killed"
    return out
  code, reason, drain = (record.get(k) for k in ("code", "reason", "drain_s"))
  out["previous_exit"] = "clean"
  if isinstance(code, int) and not isinstance(code, bool):
    out["exit_code"] = code
  if reason in LISTEND_EXIT_REASONS:
    out["exit_reason"] = reason
  if isinstance(drain, int | float) and not isinstance(drain, bool):
    out["drain_s"] = float(drain)
  return out


def collect_last_exit(archive_dir: str | None) -> dict:
  """Read ``.listend_last_exit.json`` (byte-capped) and grade it.

  Args:
    archive_dir (str | None): Archive directory.

  Returns:
    dict: ``present``, ``mtime``, ``size``, ``record`` (the JSON object or
    None), ``invalid`` (reason or None) and the ``classify_last_exit``
    fields; or ``skipped``.

  Examples:
    >>> collect_last_exit(None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return {"skipped": "archive_dir unknown"}
  out = read_capped_json(  # noqa: F821
    os.path.join(archive_dir, LAST_EXIT_BASENAME), LAST_EXIT_MAX_BYTES
  )
  return dict(out, **classify_last_exit(out["record"]))


def parse_valkey_location(location: str) -> dict:
  """Split a ``valkey_location`` URL into socket path, db and password.

  Args:
    location (str): ``unix:///path?db=N``, ``valkey://...`` or
      ``valkeys://...``.

  Returns:
    dict: ``kind`` (``unix`` or ``other``), ``path``, ``db`` (int) and
    ``password`` (str | None; never emitted).

  Raises:
    ValueError: When the ``db`` query value is not an integer.

  Examples:
    >>> parse_valkey_location("unix:///run/valkey/valkey.sock?db=1")["db"]
    1
    >>> parse_valkey_location("valkey://valkey:6379/1")["kind"]
    'other'
  """
  parts = urllib.parse.urlsplit(location)
  if parts.scheme != "unix":
    return {"kind": "other", "path": None, "db": 0, "password": None}
  query = urllib.parse.parse_qs(parts.query)
  password = parts.password or (query.get("password") or [None])[0]
  return {
    "kind": "unix",
    "path": parts.path,
    "db": int((query.get("db") or ["0"])[0]),
    "password": password,
  }


class RespError(Exception):
  """A Valkey error reply (``-ERR ...``) or a malformed RESP stream.

  Subclasses ``Exception``; the message is the server's error text.
  """


class _Resp:
  """Minimal RESP2 client over one connected socket (pipelined requests).

  Attributes:
    sock (socket.socket): Connected unix socket.
    buf (bytearray): Received bytes not yet parsed.
  """

  def __init__(self, sock: socket.socket) -> None:
    """Wrap a connected socket.

    Args:
      sock (socket.socket): Connected socket with a timeout set.

    Returns:
      None

    Examples:
      >>> _Resp(socket.socket(socket.AF_UNIX)).buf
      bytearray(b'')
    """
    self.sock = sock
    self.buf = bytearray()

  def send(self, commands: list[tuple[str, ...]]) -> None:
    """Send several commands in one write (read-only commands only).

    Args:
      commands (list[tuple[str, ...]]): Each command and its arguments.

    Returns:
      None

    Raises:
      ValueError: For a command outside ``READ_ONLY_COMMANDS``.

    Examples:
      >>> _Resp(socket.socket(socket.AF_UNIX)).send([("SET", "k", "v")])
      Traceback (most recent call last):
      ...
      ValueError: refusing non-read-only command SET
    """
    out = bytearray()
    for cmd in commands:
      if cmd[0] not in READ_ONLY_COMMANDS:
        raise ValueError(f"refusing non-read-only command {cmd[0]}")
      out += b"*%d\r\n" % len(cmd)
      for arg in cmd:
        data = arg.encode("utf-8")
        out += b"$%d\r\n%s\r\n" % (len(data), data)
    self.sock.sendall(bytes(out))

  def _fill(self) -> None:
    """Receive more bytes into ``buf``.

    Returns:
      None

    Raises:
      RespError: When the server closed the connection.

    Examples:
      >>> _Resp(socket.socket(socket.AF_UNIX))._fill()  # doctest: +SKIP
    """
    chunk = self.sock.recv(65536)
    if not chunk:
      raise RespError("connection closed")
    self.buf += chunk

  def _line(self) -> bytes:
    """Return one ``\\r\\n``-terminated header line without the terminator.

    Returns:
      bytes: The line.

    Raises:
      RespError: When the line exceeds ``VALKEY_LINE_MAX_BYTES``.

    Examples:
      >>> r = _Resp(socket.socket(socket.AF_UNIX))
      >>> r.buf += b"+OK\\r\\n"
      >>> r._line()
      b'+OK'
    """
    while (idx := self.buf.find(b"\r\n")) < 0:
      if len(self.buf) > VALKEY_LINE_MAX_BYTES:
        raise RespError("reply line over cap")
      self._fill()
    line = bytes(self.buf[:idx])
    del self.buf[: idx + 2]
    return line

  def read(self) -> Any:
    """Parse one reply.

    Returns:
      Any: ``str`` (simple), ``int``, ``bytes`` or None (bulk), or a list
      (array).

    Raises:
      RespError: For an error reply, an oversized bulk or an unknown type.

    Examples:
      >>> r = _Resp(socket.socket(socket.AF_UNIX))
      >>> r.buf += b"*2\\r\\n$1\\r\\n0\\r\\n*1\\r\\n$1\\r\\nk\\r\\n"
      >>> r.read()
      [b'0', [b'k']]
    """
    line = self._line()
    kind, rest = line[:1], line[1:]
    if kind == b"+":
      return rest.decode("utf-8", "replace")
    if kind == b"-":
      raise RespError(rest.decode("utf-8", "replace")[:200])
    if kind == b":":
      return int(rest)
    if kind == b"$":
      size = int(rest)
      if size < 0:
        return None
      if size > VALKEY_BULK_MAX_BYTES:
        raise RespError(f"bulk reply over cap size={size}")
      while len(self.buf) < size + 2:
        self._fill()
      data = bytes(self.buf[:size])
      del self.buf[: size + 2]
      return data
    if kind == b"*":
      n = int(rest)
      return None if n < 0 else [self.read() for _ in range(n)]
    raise RespError(f"unknown reply type {kind!r}")


def _key_ages(
  resp: _Resp, prefix: str, keys: list[str], now: float
) -> list[float | None]:
  """Return the age of each key, read with one pipelined batch.

  ``recent_host`` stores its write epoch (``GETRANGE`` capped at
  ``VALKEY_VALUE_MAX_BYTES``); the other prefixes get
  ``RECENT_HOST_TTL_SECONDS - TTL`` (their TTL is rewritten on each write).

  Args:
    resp (_Resp): Connected client.
    prefix (str): Key prefix of ``keys``.
    keys (list[str]): Keys to read.
    now (float): Reference time (unix seconds).

  Returns:
    list[float | None]: Age in seconds per key; None when the key vanished,
    has no TTL or holds no epoch.

  Examples:
    >>> _key_ages(None, "recent_host:", [], 0.0)
    []
  """
  if not keys:
    return []
  by_value = prefix == VALKEY_PREFIXES["recent_host"]
  last = str(VALKEY_VALUE_MAX_BYTES - 1)
  resp.send(
    [("GETRANGE", k, "0", last) if by_value else ("TTL", k) for k in keys]
  )
  ages: list[float | None] = []
  for _ in keys:
    reply = resp.read()
    if by_value:
      text = (reply or b"").decode("ascii", "replace").strip()
      ages.append(now - int(text) if text.isdigit() else None)
    else:
      ok = isinstance(reply, int) and reply >= 0
      ages.append(float(RECENT_HOST_TTL_SECONDS - reply) if ok else None)
  return ages


def _scan_prefix(
  resp: _Resp, prefix: str, key_budget: int, deadline: float, now: float
) -> tuple[dict, dict[str, float]]:
  """Bounded ``SCAN MATCH <prefix>*`` with an age read per key.

  Args:
    resp (_Resp): Connected client (db already selected).
    prefix (str): Key prefix.
    key_budget (int): Most keys read.
    deadline (float): ``time.monotonic()`` deadline.
    now (float): Reference time (unix seconds).

  Returns:
    tuple[dict, dict[str, float]]: Per-prefix section (``count``,
    ``truncated``, ``scan_calls``, ``age_unknown``, ``age_histogram``) and
    the host (key suffix) to age map.

  Examples:
    >>> _scan_prefix(None, "x:", 0, 0.0, 0.0)[0]["truncated"]
    True
  """
  cursor, calls, truncated = "0", 0, False
  seen: dict[str, float | None] = {}
  while True:
    if (
      len(seen) >= key_budget
      or calls >= VALKEY_SCAN_CALL_BUDGET
      or time.monotonic() > deadline
    ):
      truncated = True
      break
    resp.send(
      [("SCAN", cursor, "MATCH", f"{prefix}*", "COUNT", str(VALKEY_SCAN_COUNT))]
    )
    reply = resp.read()
    calls += 1
    cursor = reply[0].decode("ascii")
    batch = []
    for raw in reply[1]:
      key = raw.decode("utf-8", "replace")
      if key not in seen and key not in batch:
        batch.append(key)
    room = key_budget - len(seen)
    truncated = len(batch) > room
    batch = batch[:room]
    seen.update(zip(batch, _key_ages(resp, prefix, batch, now), strict=True))
    if truncated or cursor == "0":
      break
  ages = {k[len(prefix) :]: a for k, a in seen.items() if a is not None}
  section = {
    "prefix": prefix,
    "count": len(seen),
    "truncated": truncated,
    "scan_calls": calls,
    "age_source": "value"
    if prefix == VALKEY_PREFIXES["recent_host"]
    else "ttl",
    "age_unknown": len(seen) - len(ages),
    "age_histogram": _age_histogram(list(ages.values())),
  }
  return section, ages


def collect_valkey(
  location: str, key_budget: int, now: float
) -> tuple[dict, dict[str, float] | None]:
  """Read the listend key families over the configured unix socket.

  Args:
    location (str): ``valkey_location`` URL.
    key_budget (int): Keys read per prefix.
    now (float): Reference time (unix seconds).

  Returns:
    tuple[dict, dict[str, float] | None]: The ``valkey`` section, and
    ``recent_host`` ages by host when that scan was complete (else None).

  Examples:
    >>> collect_valkey("valkey://valkey:6379/1", 10, 0.0)[0]
    {'skipped': 'valkey location is not a unix socket'}
  """
  loc = parse_valkey_location(location)
  if loc["kind"] != "unix":
    return {"skipped": "valkey location is not a unix socket"}, None
  if not os.path.exists(loc["path"]):
    return {"skipped": f"valkey socket absent: {loc['path']}"}, None
  deadline = time.monotonic() + VALKEY_TIME_BUDGET_S
  out: dict = {"socket": loc["path"], "db": loc["db"], "prefixes": {}}
  recent: dict[str, float] | None = None
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
    sock.settimeout(VALKEY_SOCKET_TIMEOUT_S)
    sock.connect(loc["path"])
    resp = _Resp(sock)
    if loc["password"]:
      resp.send([("AUTH", loc["password"])])
      resp.read()
    resp.send([("SELECT", str(loc["db"]))])
    resp.read()
    for name, prefix in VALKEY_PREFIXES.items():
      section, ages = _scan_prefix(resp, prefix, key_budget, deadline, now)
      out["prefixes"][name] = section
      if name == "recent_host" and not section["truncated"]:
        recent = ages
  return out, recent


def compare_current_recent_host(
  current_ages: dict[str, float], recent_ages: dict[str, float] | None
) -> dict:
  """Find fresh ``current`` files whose ``recent_host`` key is missing or lags.

  Only dotted host names count: listend skips ``recent_host`` for names
  without a dot.

  Args:
    current_ages (dict[str, float]): Host to ``current`` age (seconds).
    recent_ages (dict[str, float] | None): Host to ``recent_host`` age, or
      None when the ``recent_host`` scan was skipped or truncated.

  Returns:
    dict: ``fresh_hosts``, ``missing``, ``lagging`` and ``samples`` (at
    most ``LIST_CAP``), or ``skipped``.

  Examples:
    >>> compare_current_recent_host({"a.x": 5.0}, {})["missing"]
    1
  """
  if recent_ages is None:
    return {"skipped": "recent_host scan skipped or truncated"}
  fresh = {
    h: a
    for h, a in current_ages.items()
    if "." in h and 0 <= a <= JOIN_FRESH_CURRENT_S
  }
  bad = []
  for host, age in sorted(fresh.items(), key=lambda kv: (kv[1], kv[0])):
    rh = recent_ages.get(host)
    if rh is None or rh - age > JOIN_SLACK_S:
      bad.append(
        {
          "host": host,
          "current_age_s": round(age, 3),
          "recent_host_age_s": None if rh is None else round(rh, 3),
        }
      )
  missing = sum(1 for b in bad if b["recent_host_age_s"] is None)
  return {
    "fresh_hosts": len(fresh),
    "missing": missing,
    "lagging": len(bad) - missing,
    "samples": bad[:LIST_CAP],
    "samples_truncated": max(0, len(bad) - LIST_CAP),
  }


def live_db_config() -> tuple[bool | str, str]:
  """Read ``listend_db_ingest_enabled`` and ``host_name_ext`` (``conf_parser``).

  Returns:
    tuple[bool | str, str]: The live DB setting, or the read error text
    (``<type>: <message>``, at most 200 characters) when unreadable; and
    the host directory suffix (empty when unreadable).

  Examples:
    >>> type(live_db_config()[0]) in (bool, str)
    True
  """
  try:
    from hpcperfstats.dbload.lib import conf_parser as cfg

    enabled = bool(cfg.get_listend_db_ingest_enabled())
    host_ext = str(cfg.get_host_name_ext() or "").strip()
  except Exception as exc:
    return f"{type(exc).__name__}: {exc}"[:200], ""
  return enabled, host_ext


def listend_started_at(proc_root: str = "/proc") -> float | None:
  """Return the start time of the newest ``listend.py`` process.

  The process title is ``listend.py [main]``; its cmdline holds
  ``listend.py``. Start time = ``btime`` (``/proc/stat``) plus field 22 of
  ``/proc/<pid>/stat`` in clock ticks.

  Args:
    proc_root (str): procfs mount (tests pass a fake tree).

  Returns:
    float | None: Unix start time, or None when no process matched.

  Examples:
    >>> listend_started_at("/nonexistent-proc") is None
    True
  """
  try:
    with open(os.path.join(proc_root, "stat"), encoding="ascii") as fh:
      btime = next(
        int(line.split()[1]) for line in fh if line.startswith("btime ")
      )
    names = os.listdir(proc_root)
  except OSError, StopIteration, ValueError, IndexError:
    return None
  ticks = os.sysconf("SC_CLK_TCK")
  starts = []
  for pid in names:
    if not pid.isdigit():
      continue
    base = os.path.join(proc_root, pid)
    try:
      with open(os.path.join(base, "cmdline"), "rb") as fh:
        if b"listend.py" not in fh.read(4096):
          continue
      with open(os.path.join(base, "stat"), encoding="ascii") as fh:
        fields = fh.read(4096).rsplit(")", 1)[1].split()
      starts.append(btime + int(fields[19]) / ticks)
    except OSError, IndexError, ValueError:
      continue
  return max(starts) if starts else None


def live_segments_since(
  archive_dir: str, host_ext: str, since: float, deadline: float
) -> tuple[list[tuple[int, str, int]], dict]:
  """Pick each host's live ``current`` segment opened after ``since``.

  sync_timedb never ingests a live segment, so every row of its samples in
  ``host_data`` came from listend; a closed segment is usually ingested by
  sync already and would hide a listend that writes nothing (hpcperfstats04
  2026-12-18). The segment is ``current`` in a host directory ending in
  ``host_ext`` (as discover filters), whose digit-named link (the first
  sample's unix second) is at or after ``since``, non-empty and at most
  ``LIVE_COMPLETE_MAX_FILE_BYTES``.

  Args:
    archive_dir (str): Archive directory.
    host_ext (str): ``[DEFAULT] host_name_ext``; empty accepts every host.
    since (float): Earliest name epoch (listend start plus slack).
    deadline (float): ``time.monotonic()`` deadline of the walk.

  Returns:
    tuple[list[tuple[int, str, int]], dict]: ``(epoch, path, size)`` per
    host, newest first, at most ``LIVE_COMPLETE_HOSTS``; counters
    ``hosts``, ``hosts_with_segment``, ``oversize`` and ``truncated``.

  Examples:
    >>> live_segments_since("/nonexistent-x", "", 0.0, 0.0)[0]
    []
  """
  counters = {
    "hosts": 0,
    "hosts_with_segment": 0,
    "oversize": 0,
    "truncated": False,
  }
  found: list[tuple[int, str, int]] = []
  try:
    hosts = [
      e
      for e in os.scandir(archive_dir)
      if not e.name.startswith(".")
      and e.name.endswith(host_ext)
      and e.is_dir(follow_symlinks=False)
    ]
  except OSError:
    return [], counters
  for host in hosts:
    if counters["hosts"] >= ARCHIVE_HOST_BUDGET or time.monotonic() > deadline:
      counters["truncated"] = True
      break
    counters["hosts"] += 1
    current = os.path.join(host.path, "current")
    best = None
    try:
      live = os.stat(current)
      with os.scandir(host.path) as it:
        for entry in it:
          if not DIGIT_NAME_RE.match(entry.name) or int(entry.name) < since:
            continue
          if entry.stat(follow_symlinks=False).st_ino != live.st_ino:
            continue
          if not 0 < live.st_size <= LIVE_COMPLETE_MAX_FILE_BYTES:
            counters["oversize"] += live.st_size > 0
            break
          best = (int(entry.name), current, int(live.st_size))
          break
    except OSError:
      continue
    if best is not None:
      counters["hosts_with_segment"] += 1
      found.append(best)
  found.sort(reverse=True)
  return found[:LIVE_COMPLETE_HOSTS], counters


def spread_pick(items: list, k: int) -> list:
  """Pick ``k`` items spread evenly across ``items`` (ends included).

  Args:
    items (list): Sorted candidates.
    k (int): How many to pick.

  Returns:
    list: At most ``k`` distinct items in order.

  Examples:
    >>> spread_pick([1, 2, 3, 4, 5, 6, 7], 3)
    [1, 4, 7]
    >>> spread_pick([1, 2], 3)
    [1, 2]
  """
  if len(items) <= k:
    return list(items)
  if k == 1:
    return [items[-1]]
  idx = sorted({round(i * (len(items) - 1) / (k - 1)) for i in range(k)})
  return [items[i] for i in idx]


def expected_sample_keys(path: str, newest: float) -> dict:
  """Parse one raw segment the way sync_timedb ingests it.

  Runs the canonical contents path of
  ``sync_timedb._parse_stats_file_payload_impl``: ``parse_stats_lines``
  (Codon when the bridge is enabled, else the CPython twin) over every line
  decoded by ``_decode_stats_readline``, ``build_stats_dataframes``, then
  ``compute_deltas_and_arc`` when the rows carry no ``arc`` yet. Seconds
  after ``newest`` are dropped. The file's first sample second (the sample
  the ``$`` header message carries) is always picked, plus up to
  ``LIVE_COMPLETE_SAMPLES_PER_HOST`` of the rest spread across the file.
  A key is ``(type, event, dev)`` with ``dev`` as the COPY writer
  stores it (``_copy_dev_text``, which needs Django set up).

  Read-only: ingest's parse persists ``%affinity`` and sentinel marks to
  side tables through ``monitor_mark_side_ingest.persist_monitor_marks``,
  so that function is replaced by a no-op for the duration of the parse.

  Args:
    path (str): Closed segment path (read only, size checked by the caller).
    newest (float): Latest sample second to pick.

  Returns:
    dict: ``(host, second)`` to the set of expected keys.

  Examples:
    >>> expected_sample_keys("/nonexistent-x", 0.0)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.django_bootstrap import ensure_django

  ensure_django()
  from hpcperfstats.dbload.lib import (
    monitor_mark_side_ingest as side,
    sync_timedb_parsing as stp,
  )
  from hpcperfstats.dbload.lib.sync_timedb_host_data_insert import (
    _copy_dev_text,
  )

  with open(path, "rb") as fh:
    data = fh.read(LIVE_COMPLETE_MAX_FILE_BYTES + 1)
  lines = [stp._decode_stats_readline(raw) for raw in data.splitlines(True)]
  del data
  carry = stp.DeltaCarryState()
  persist = side.persist_monitor_marks
  side.persist_monitor_marks = lambda _marks: None
  try:
    stats_list, proc_list = stp.parse_stats_lines(lines, 0, delta_carry=carry)
    del lines
    frame, _proc = stp.build_stats_dataframes(stats_list, proc_list)
    if not frame.empty and "arc" not in frame.columns:
      frame = stp.compute_deltas_and_arc(frame, carry=carry)
  finally:
    side.persist_monitor_marks = persist
  if frame.empty:
    return {}
  keys: dict[tuple[str, int], set] = {}
  for t, host, typ, event, dev in zip(
    frame["time"],
    frame["host"],
    frame["type"],
    frame["event"],
    frame["dev"],
    strict=True,
  ):
    second = int(float(t) // 1)
    keys.setdefault((str(host), second), set()).add(
      (str(typ), str(event), _copy_dev_text(dev))
    )
  seconds = sorted({s for _h, s in keys})
  usable = [s for s in seconds if s <= newest]
  chosen = set(usable[:1]) | set(
    spread_pick(usable[1:], LIVE_COMPLETE_SAMPLES_PER_HOST)
  )
  return {hs: k for hs, k in keys.items() if hs[1] in chosen}


def compare_sample(
  query: Any, segment: str, host: str, second: int, expected: set
) -> dict:
  """Compare the ``host_data`` keys of one (host, second) with the file.

  Args:
    query (Any): ``query(host, second) -> list[tuple[str, str, str]]``
      returning the ``(type, event, dev)`` rows in
      ``[second, second + 1)``; raises ``QueryError`` on a DB error.
    segment (str): Segment path (reported).
    host (str): Hostname token of the sample line.
    second (int): Unix second of the sample.
    expected (set): Keys the archived file ingest would write.

  Returns:
    dict: ``segment``, ``host``, ``second``, ``expected_n``, ``db_n``,
    ``missing_n``, ``missing`` (at most ``LIVE_COMPLETE_MISSING_CAP``
    ``type/event/dev`` strings), ``extra_n`` and ``db_error`` (None, or
    ``timeout`` / ``row_limit`` / the error text).

  Examples:
    >>> compare_sample(
    ...   lambda h, s: [("cpu", "user", "")],
    ...   "f",
    ...   "h",
    ...   5,
    ...   {("cpu", "user", ""), ("mem", "free", "")},
    ... )["missing"]
    ['mem/free/']
  """
  out: dict[str, Any] = {
    "segment": segment,
    "host": host,
    "second": second,
    "expected_n": len(expected),
    "db_n": 0,
    "missing_n": 0,
    "missing": [],
    "extra_n": 0,
    "db_error": None,
  }
  try:
    rows = query(host, second)
  except QueryError as exc:  # noqa: F821
    out["db_error"] = "timeout" if exc.timeout else str(exc)[:200]
    return out
  if len(rows) >= LIVE_COMPLETE_ROW_LIMIT:
    out["db_error"] = "row_limit"
  have = {(str(t), str(e), str(d or "")) for t, e, d in rows}
  missing = sorted(expected - have)
  out.update(
    db_n=len(have),
    missing_n=len(missing),
    missing=["/".join(k) for k in missing[:LIVE_COMPLETE_MISSING_CAP]],
    extra_n=len(have - expected),
  )
  return out


def collect_live_db_complete(
  archive_dir: str | None,
  enabled: bool | str,
  started_at: float | None,
  host_ext: str,
  now: float,
  query: Any,
) -> dict:
  """Check that samples listend wrote live are complete in ``host_data``.

  sync_timedb treats a present (host, unix second) as ingested and never
  backfills it from the archive, so a live sample with fewer keys than the
  archived file ingest would write is lost for good.

  Args:
    archive_dir (str | None): Archive directory.
    enabled (bool | str): ``listend_db_ingest_enabled``, or why it could
      not be read.
    started_at (float | None): listend process start (unix seconds).
    host_ext (str): ``[DEFAULT] host_name_ext``.
    now (float): Reference time (unix seconds).
    query (Any): ``query(host, second)``; called lazily, so a run without
      samples opens no DB session.

  Returns:
    dict: ``listend_started_at``, ``scan`` counters, ``segments``,
    ``parse_errors`` (capped) and ``samples`` (``compare_sample`` rows).

  Raises:
    SectionSkipped: Live DB off or unknown, archive or listend start
      unknown, or no live segment opened since listend started.

  Examples:
    >>> try:
    ...   collect_live_db_complete(None, True, 1.0, "", 2.0, None)
    ... except SectionSkipped as exc:
    ...   print(exc)
    archive_dir unknown
  """
  if isinstance(enabled, str):
    raise SectionSkipped(  # noqa: F821
      f"listend_db_ingest_enabled unreadable: {enabled}"
    )
  if not enabled:
    raise SectionSkipped("live DB ingest off")  # noqa: F821
  if not archive_dir:
    raise SectionSkipped("archive_dir unknown")  # noqa: F821
  if started_at is None:
    raise SectionSkipped("no listend.py process found")  # noqa: F821
  deadline = time.monotonic() + LIVE_COMPLETE_TIME_BUDGET_S
  segments, scan = live_segments_since(
    archive_dir, host_ext, started_at + LIVE_COMPLETE_START_SLACK_S, deadline
  )
  if not segments:
    raise SectionSkipped(  # noqa: F821
      f"no live segment opened after listend start {started_at:.0f}"
      f" (+{LIVE_COMPLETE_START_SLACK_S:.0f}s) in {scan['hosts']} hosts"
    )
  samples: list[dict] = []
  parse_errors: list[str] = []
  for _epoch, path, _size in segments:
    if time.monotonic() > deadline:
      scan["truncated"] = True
      break
    try:
      keys = expected_sample_keys(path, now - LIVE_COMPLETE_MIN_AGE_S)
    except Exception as exc:
      parse_errors.append(f"{path}: {type(exc).__name__}: {exc}"[:300])
      continue
    for (host, second), expected in sorted(keys.items()):
      samples.append(compare_sample(query, path, host, second, expected))
  return {
    "listend_started_at": started_at,
    "scan": scan,
    "segments": len(segments),
    "parse_errors": parse_errors[:LIVE_COMPLETE_HOSTS],
    "samples": samples[: LIVE_COMPLETE_HOSTS * LIVE_COMPLETE_SAMPLES_PER_HOST],
  }


def readonly_db(col: _Collector) -> Any:  # noqa: F821
  """Return a lazy ``run(section, label, sql, params)`` on one DB session.

  The first call sets up Django like the pipeline and wraps the connection
  in ``ReadOnlySession`` (``DB_STATEMENT_TIMEOUT_MS``), which proves the
  session read-only before every query. A failed setup is noted under the
  calling section and retried by the next call.

  Args:
    col (_Collector): Error sink.

  Returns:
    Any: The run callable; ``run.close()`` closes the connection.

  Examples:
    >>> callable(readonly_db(_Collector()))
    True
  """
  state: dict[str, Any] = {}

  def run(section: str, label: str, sql: str, params: dict) -> list[dict]:
    """Run one read-only query for ``section``.

    Args:
      section (str): Facts section the query serves (error attribution).
      label (str): Query label (``ReadOnlySession.run``).
      sql (str): Parameterized SQL.
      params (dict): Query parameters.

    Returns:
      list[dict]: Rows keyed by column name.

    Raises:
      SectionSkipped: Django setup failed or the session is not read-only.
      QueryError: Statement timeout or another database error.

    Examples:
      >>> run("x", "N", "SELECT 1 AS n", {})  # doctest: +SKIP
      [{'n': 1}]
    """
    if "session" not in state:
      try:
        from hpcperfstats.dbload.lib.django_bootstrap import ensure_django

        ensure_django()
        from django.db import connection

        state["session"] = ReadOnlySession(  # noqa: F821
          connection, DB_STATEMENT_TIMEOUT_MS
        )
      except Exception as exc:
        col.note(section, exc)
        raise SectionSkipped(  # noqa: F821
          f"django setup failed: {type(exc).__name__}"
        ) from exc
    try:
      return state["session"].run(label, sql, params)
    except ReadOnlyError as exc:  # noqa: F821
      raise SectionSkipped(f"db session {exc.kind}: {exc}") from exc  # noqa: F821

  def close() -> None:
    """Close the DB connection when a session was opened.

    Returns:
      None

    Examples:
      >>> close()  # doctest: +SKIP
    """
    if "session" in state:
      state["session"].connection.close()

  run.close = close
  return run


def _utc(sec: float) -> Any:
  """Return the aware UTC datetime of a unix time (a literal query bound).

  Args:
    sec (float): Unix seconds.

  Returns:
    Any: ``datetime`` in UTC.

  Examples:
    >>> _utc(0).isoformat()
    '1970-01-01T00:00:00+00:00'
  """
  from datetime import UTC, datetime

  return datetime.fromtimestamp(sec, tz=UTC)


def live_db_query(db: Any) -> Any:
  """Return ``query(host, second)`` over ``readonly_db``'s ``run``.

  Args:
    db (Any): ``run(section, label, sql, params)`` from ``readonly_db``.

  Returns:
    Any: The query callable.

  Examples:
    >>> callable(live_db_query(readonly_db(_Collector())))
    True
  """

  def query(host: str, second: int) -> list[tuple[str, str, str]]:
    """Fetch the ``(type, event, dev)`` rows of one host second.

    Args:
      host (str): Hostname token.
      second (int): Unix second.

    Returns:
      list[tuple[str, str, str]]: Rows, at most
      ``LIVE_COMPLETE_ROW_LIMIT``.

    Examples:
      >>> query("h", 1)  # doctest: +SKIP
    """
    params = {
      "host": host,
      "lo": _utc(second),
      "hi": _utc(second + 1),
      "limit": LIVE_COMPLETE_ROW_LIMIT,
    }
    rows = db(
      "live_db_complete", "LIVE_COMPLETE_KEYS", LIVE_COMPLETE_SQL, params
    )
    return [(r["type"], r["event"], r["dev"]) for r in rows]

  return query


def sentinel_hosts(
  current_ages: dict[str, float], host_ext: str, n: int = SENTINEL_HOSTS
) -> list[str]:
  """Pick the ``n`` hosts whose ``current`` changed last.

  A host directory name is the hostname token of the monitor sample line,
  the ``host_data.host`` value (``listend.py`` names the directory from
  it). Directories without ``host_ext`` are not compute hosts (as discover
  filters them). A host whose ``current`` is older than the window start
  sent no sample in the window, so it is not sampled (and a site with no
  such host opens no DB session).

  Args:
    current_ages (dict[str, float]): Host directory to ``current`` age
      (archive census).
    host_ext (str): ``[DEFAULT] host_name_ext``; empty accepts every host.
    n (int): Most hosts returned.

  Returns:
    list[str]: Hosts, freshest first.

  Examples:
    >>> sentinel_hosts({"a.x": 9.0, "b.x": 1.0, "c.y": 0.0}, ".x")
    ['b.x', 'a.x']
  """
  oldest = SENTINEL_LAG_S + SENTINEL_WINDOW_S
  hosts = sorted(
    (age, h)
    for h, age in current_ages.items()
    if h.endswith(host_ext) and age <= oldest
  )
  return [h for _age, h in hosts[:n]]


def collect_repeat_headers(
  archive_dir: str | None, hosts: list[str], started_at: float | None
) -> dict:
  """Find samples archived twice since listend started.

  listend's duplicate guard skips a sample whose header line it already
  appended for the host, so a header that repeats in one segment means a
  resend was archived again.

  Args:
    archive_dir (str | None): Archive directory.
    hosts (list[str]): Host directory names to read.
    started_at (float | None): listend process start (unix seconds).

  Returns:
    dict: ``hosts_read``, ``headers`` checked, ``repeat_n`` repeated
    headers and ``repeats`` (capped ``host``, ``header``, ``copies``).

  Raises:
    SectionSkipped: Archive, listend start or fresh hosts unknown, or no
      ``current`` could be read.

  Examples:
    >>> try:
    ...   collect_repeat_headers(None, [], 1.0)
    ... except SectionSkipped as exc:
    ...   print(exc)
    archive_dir unknown
  """
  if not archive_dir:
    raise SectionSkipped("archive_dir unknown")  # noqa: F821
  if started_at is None:
    raise SectionSkipped("no listend.py process found")  # noqa: F821
  read = headers = 0
  repeats: list[dict] = []
  for host in hosts:
    try:
      with open(os.path.join(archive_dir, host, "current"), "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        fh.seek(max(0, size - REPEAT_TAIL_BYTES))
        tail = fh.read(REPEAT_TAIL_BYTES)
    except OSError:
      continue
    read += 1
    counts: dict[bytes, int] = {}
    for m in SAMPLE_HEADER_RE.finditer(tail):
      if float(m[1]) > started_at:
        counts[m[0]] = counts.get(m[0], 0) + 1
    headers += len(counts)
    repeats.extend(
      {"host": host, "header": line.decode("ascii", "replace"), "copies": n}
      for line, n in counts.items()
      if n > 1
    )
  if not read:
    raise SectionSkipped("no fresh current file could be read")  # noqa: F821
  return {
    "hosts_read": read,
    "headers": headers,
    "repeat_n": len(repeats),
    "repeats": repeats[:REPEAT_CAP],
  }


def _series_key(row: dict) -> tuple[str, str, str, int]:
  """Return the ``(type, event, dev, code)`` key of a rows or runs row.

  Args:
    row (dict): Query row with ``type``, ``event``, ``dev`` and ``code``.

  Returns:
    tuple[str, str, str, int]: Series key (``dev`` ``''`` when NULL).

  Examples:
    >>> _series_key({"type": "t", "event": "e", "dev": None, "code": -14.0})
    ('t', 'e', '', -14)
  """
  return (
    str(row["type"]),
    str(row["event"]),
    str(row["dev"] or ""),
    int(row["code"]),
  )


def collect_sentinel_summary(hosts: list[str], now: float, run: Any) -> dict:
  """Check that every -13 / -14 ``host_data`` series has a summary run.

  Job Detail explains these codes only from ``host_sentinel_summary``
  (``sentinel_reasons.load_sentinel_runs``); a run merge that fails logs
  ERROR and keeps the rows, so the codes would stay unexplained.

  Args:
    hosts (list[str]): ``host_data`` host names to sample.
    now (float): Reference time (unix seconds).
    run (Any): ``run(label, sql, params) -> list[dict]``; raises
      ``QueryError`` on a DB error and ``SectionSkipped`` when no session.

  Returns:
    dict: ``window`` (``lo`` / ``hi``), per-host ``hosts`` rows
    (``series_n``, ``missing_n``, ``db_error``), ``series_n``,
    ``covered_n``, ``missing_n`` and ``missing`` (at most
    ``SENTINEL_MISSING_CAP`` series with ``rows``, ``first``, ``last``).

  Raises:
    SectionSkipped: No host to sample.

  Examples:
    >>> collect_sentinel_summary(["h"], 7200.0, lambda *a: [])["series_n"]
    0
  """
  if not hosts:
    raise SectionSkipped("no archive host to sample")  # noqa: F821
  hi = now - SENTINEL_LAG_S
  lo = hi - SENTINEL_WINDOW_S
  out: dict[str, Any] = {
    "window": {"lo": lo, "hi": hi},
    "hosts": [],
    "series_n": 0,
    "covered_n": 0,
    "missing_n": 0,
    "missing": [],
  }
  for host in hosts:
    params = {
      "host": host,
      "lo": _utc(lo),
      "hi": _utc(hi),
      "limit": SENTINEL_ROW_LIMIT,
    }
    row_out = {"host": host, "series_n": 0, "missing_n": 0, "db_error": None}
    out["hosts"].append(row_out)
    try:
      rows = run("SENTINEL_ROWS", SENTINEL_ROWS_SQL, params)
      runs = {
        _series_key(r) for r in run("SENTINEL_RUNS", SENTINEL_RUNS_SQL, params)
      }
    except QueryError as exc:  # noqa: F821
      row_out["db_error"] = "timeout" if exc.timeout else str(exc)[:200]
      continue
    missing = [r for r in rows if _series_key(r) not in runs]
    row_out.update(series_n=len(rows), missing_n=len(missing))
    out["series_n"] += len(rows)
    out["missing_n"] += len(missing)
    for r in missing:
      typ, event, dev, code = _series_key(r)
      out["missing"].append(
        {
          "host": host,
          "type": typ,
          "event": event,
          "dev": dev,
          "code": code,
          "rows": int(r["n"]),
          "first": r["first"].timestamp(),
          "last": r["last"].timestamp(),
        }
      )
  out["covered_n"] = out["series_n"] - out["missing_n"]
  out["missing"] = out["missing"][:SENTINEL_MISSING_CAP]
  return out


def build_parser() -> argparse.ArgumentParser:
  """Return the collector's argument parser.

  Returns:
    argparse.ArgumentParser: Parser for ``collect(argv)``.

  Examples:
    >>> build_parser().parse_args([]).archive_host_budget
    5000
  """
  p = argparse.ArgumentParser(
    prog="collect_facts.py", description=__doc__.split("\n")[0]
  )
  p.add_argument("--archive-dir", default=None)
  p.add_argument("--valkey-location", default=None)
  hidden = argparse.SUPPRESS
  p.add_argument(
    "--archive-host-budget", type=int, default=ARCHIVE_HOST_BUDGET, help=hidden
  )
  p.add_argument(
    "--archive-stat-budget", type=int, default=ARCHIVE_STAT_BUDGET, help=hidden
  )
  p.add_argument(
    "--valkey-key-budget", type=int, default=VALKEY_KEY_BUDGET, help=hidden
  )
  p.add_argument("--now", type=float, default=None, help=hidden)
  p.add_argument("--listend-started-at", type=float, default=None, help=hidden)
  return p


def collect(argv: list[str] | None = None) -> dict:
  """Build the facts document.

  Args:
    argv (list[str] | None): CLI arguments (``sys.argv[1:]`` when None).

  Returns:
    dict: The facts document (``facts_schema.json``).

  Examples:
    >>> collect(
    ...   ["--archive-dir", "/nonexistent-a", "--valkey-location", "valkey://v"]
    ... )["valkey"]
    {'skipped': 'valkey location is not a unix socket'}
  """
  args = build_parser().parse_args(argv)
  now = args.now if args.now is not None else time.time()
  col = _Collector()  # noqa: F821
  cfg = resolve_config(args, col)
  budgets = {
    "hosts": args.archive_host_budget,
    "stats": args.archive_stat_budget,
    "time_s": ARCHIVE_TIME_BUDGET_S,
  }
  archive_dir = cfg["archive_dir"]
  archive = col.guard("archive", collect_archive, archive_dir, budgets, now)
  current_ages: dict[str, float] = {}
  if isinstance(archive, tuple):
    archive, current_ages = archive
  valkey = col.guard(
    "valkey",
    collect_valkey,
    cfg["valkey_location"],
    args.valkey_key_budget,
    now,
  )
  recent_ages = None
  if isinstance(valkey, tuple):
    valkey, recent_ages = valkey
  join = (
    {"skipped": "archive section skipped"}
    if "skipped" in archive
    else col.guard(
      "current_vs_recent_host",
      compare_current_recent_host,
      current_ages,
      recent_ages,
    )
  )
  enabled, host_ext = live_db_config()
  started = (
    args.listend_started_at
    if args.listend_started_at is not None
    else listend_started_at()
  )
  db = readonly_db(col)
  # Pipeline modules log to stdout, which carries only the facts document.
  with contextlib.redirect_stdout(sys.stderr):
    try:
      complete = col.guard(
        "live_db_complete",
        collect_live_db_complete,
        archive_dir,
        enabled,
        started,
        host_ext,
        now,
        live_db_query(db),
      )
      sentinel = col.guard(
        "sentinel_summary",
        collect_sentinel_summary,
        sentinel_hosts(current_ages, host_ext),
        now,
        lambda label, sql, params: db("sentinel_summary", label, sql, params),
      )
    finally:
      db.close()
  scheme = urllib.parse.urlsplit(cfg["valkey_location"]).scheme
  return {
    "schema_version": SCHEMA_VERSION,
    "collected_at": now,
    "archive_dir": archive_dir,
    "config": {"source": cfg["source"], "valkey_scheme": scheme[:20]},
    "archive": archive,
    "last_exit": col.guard("last_exit", collect_last_exit, archive_dir),
    "valkey": valkey,
    "current_vs_recent_host": join,
    "live_db_complete": complete,
    "sentinel_summary": sentinel,
    "repeat_headers": col.guard(
      "repeat_headers",
      collect_repeat_headers,
      archive_dir,
      sentinel_hosts(current_ages, host_ext, REPEAT_HOSTS),
      started,
    ),
    "errors": col.errors,
  }


def main(argv: list[str] | None = None) -> int:
  """Print the facts document as one JSON line on stdout.

  Args:
    argv (list[str] | None): CLI arguments.

  Returns:
    int: 0 (section failures are data, listed in ``errors``).

  Examples:
    >>> main(["--archive-dir", "/x"])  # doctest: +SKIP
    0
  """
  doc = collect(argv)
  sys.stdout.write(json.dumps(doc, sort_keys=True, default=str) + "\n")
  sys.stdout.flush()
  return 0


if __name__ == "__main__":
  sys.exit(main())

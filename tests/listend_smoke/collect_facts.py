"""Read-only listend facts collector, streamed into the pipeline container.

The deploy smoke wrapper runs this file, after
``tests/smoke_core/collector_base.py`` (``facts_bundle listend`` in
``tests/lib/deploy_smoke_common.sh``), as one stdin program inside the
running pipeline container (it needs the ``hpcperfstats`` data volume and
the Valkey socket mount)::

  facts_bundle listend | podman exec -i -u hpcperfstats <pipeline> python3 -I -

``_Collector`` and ``read_capped_json`` come from ``collector_base.py``,
whose docstring states the concatenation contract this file obeys.

``-I`` drops ``PYTHONPATH`` and the script directory from ``sys.path``, so
the only project code reachable is the installed ``hpcperfstats`` package,
and the only module imported from it is ``conf_parser`` (stdlib-only, no
Django) for ``archive_dir`` and ``[CACHE] valkey_location``. Everything else
is stdlib; Valkey is read with raw RESP over its unix socket (no client
library).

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

It writes nothing (no file, no Valkey write command) and signals nothing.
Output: one JSON document on stdout, shaped as ``facts_schema.json``
documents. Any section may be ``{"skipped": "<reason>"}``; per-section
failures are listed in ``errors`` and never abort the run.

Worst-case output size: about 45 KiB. The last-exit record is capped at
``LAST_EXIT_MAX_BYTES``; the lists are capped at ``NEWEST_HOSTS_N`` and
``LIST_CAP`` rows of at most one 255-byte host name each; histograms and
counters are fixed-size; ``errors`` holds at most one 500-character entry
per distinct failure of the five sections.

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
"""

import argparse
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

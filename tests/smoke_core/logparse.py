"""Parse ``podman logs --timestamps`` pipeline output into typed records.

Each input line looks like
``<RFC3339Nano ts> [<script>:<role>] <message>``, for example
``2026-11-30T13:30:38.354668854-06:00 [sync_timedb:thread:reconstruct-
coordinator] queue_orchestrator census ingest=3/0 ...``. Lines from stdlib
``logging`` or traceback continuations carry no ``[script:role]`` prefix.

The record ``kind`` comes from the caller's line signatures
(``line_signatures`` of a daemon's table, computed once per profile): the
matching signature with the highest ``KIND_PRECEDENCE`` wins; a line no
signature claims is ``error`` or ``warn`` by its leading severity word,
else ``other``. Tokens are every ``key=value`` in the message, order-free
(the first occurrence of a key wins).

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  KIND_PRECEDENCE (tuple[str, ...]): Record kinds, most specific first.
  _TS_RE (re.Pattern[str]): Leading RFC 3339 timestamp and the rest.
  _PREFIX_RE (re.Pattern[str]): ``[script:role]`` log prefix.
  _ACTION_RE (re.Pattern[str]): Leading ``ACTION_REQUIRED kind=<kind>``,
    after an optional body facet.
  _LEVEL_RE (re.Pattern[str]): Leading body facet and severity word.
  _LEVELS (dict[str, str]): Severity word to ``Record.level``.
  _TOKEN_RE (re.Pattern[str]): One ``key=value`` token.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from smoke_core.signature import BODY_FACET, LINE_KINDS, Signature

KIND_PRECEDENCE = (
  "forbidden",
  "action_required",
  "boot_ready",
  "thread_start",
  "census",
  "status",
  "progress_day",
  "stage_enter",
  "stage_exit",
  "dead_letter",
  "error",
  "warn",
  "other",
)

_TS_RE = re.compile(
  r"(?P<date>\d{4}-\d{2}-\d{2})[T ](?P<time>\d{2}:\d{2}:\d{2})"
  r"(?:\.(?P<frac>\d+))?(?P<tz>Z|[+-]\d{2}:?\d{2})(?:\s(?P<rest>.*)|$)"
)
_PREFIX_RE = re.compile(
  r"\[(?P<script>[A-Za-z0-9_.-]+)(?::(?P<role>[^\]\s]+))?\]\s?(?P<msg>.*)"
)
_ACTION_RE = re.compile(rf"{BODY_FACET}ACTION_REQUIRED kind=(?P<kind>\S+)\s*")
_LEVEL_RE = re.compile(
  rf"{BODY_FACET}(?P<level>ERROR|CRITICAL|WARNING|WARN|INFO|DEBUG)\b"
)
_LEVELS = {
  "ERROR": "error",
  "CRITICAL": "error",
  "WARNING": "warn",
  "WARN": "warn",
  "INFO": "info",
  "DEBUG": "debug",
}
_TOKEN_RE = re.compile(r"(?:^|(?<=\s))(?P<key>[A-Za-z_][\w.-]*)=(?P<val>\S*)")


@dataclass(slots=True)
class Record:
  """One parsed log line.

  Attributes:
    ts (datetime): Timezone-aware timestamp of the line.
    role (str | None): Prefix role with ``thread:`` stripped
      (``reconstruct-coordinator``, ``main``, ``worker:ingest``); None
      without a ``[script:role]`` prefix.
    kind (str): One of ``KIND_PRECEDENCE``.
    message (str): Text after the prefix (after the timestamp when there is
      no prefix).
    tokens (dict[str, str]): ``key=value`` tokens of the message; an
      ``ACTION_REQUIRED kind=`` prefix is stored as ``action_required``
      instead of ``kind``.
    raw (str): The input line without its line ending.
    script (str | None): Prefix script name (``sync_timedb``, ``listend``).
    level (str | None): ``error``, ``warn``, ``info`` or ``debug`` from the
      leading severity word, else None.
    sig_ids (tuple[str, ...]): Ids of every line signature that matched.
  """

  ts: datetime
  role: str | None
  kind: str
  message: str
  tokens: dict[str, str]
  raw: str
  script: str | None = None
  level: str | None = None
  sig_ids: tuple[str, ...] = field(default=())


def line_signatures(signatures: Iterable[Signature]) -> tuple[Signature, ...]:
  """Return a table's log-line signatures in ``KIND_PRECEDENCE`` order.

  Token, stall and ``origin="facts"`` rows classify no log line and are
  dropped. Call it once per table (``DaemonProfile.line_signatures``), not
  per line.

  Args:
    signatures (Iterable[Signature]): A daemon's signature table.

  Returns:
    tuple[Signature, ...]: Line rows, most specific kind first (stable
    within a kind).

  Examples:
    >>> from smoke_core.signature import line
    >>> [
    ...   s.id
    ...   for s in line_signatures(
    ...     [line("A", "other", "a", "#x"), line("B", "census", "b", "#x")]
    ...   )
    ... ]
    ['B', 'A']
  """
  return tuple(
    sorted(
      (s for s in signatures if s.kind in LINE_KINDS and s.origin != "facts"),
      key=lambda s: KIND_PRECEDENCE.index(s.kind),
    )
  )


def parse_timestamp(
  date: str, time: str, frac: str | None, tz: str
) -> datetime:
  """Build an aware datetime from RFC 3339 parts (nanoseconds truncated).

  Args:
    date (str): ``YYYY-MM-DD``.
    time (str): ``HH:MM:SS``.
    frac (str | None): Fractional-second digits, any length.
    tz (str): ``Z`` or ``+HH:MM`` / ``-HHMM``.

  Returns:
    datetime: Timestamp with a fixed-offset ``tzinfo``.

  Examples:
    >>> parse_timestamp("2026-11-30", "13:30:38", "354668854", "-06:00")
    ... # doctest: +NORMALIZE_WHITESPACE
    datetime.datetime(2026, 11, 30, 13, 30, 38, 354668,
      tzinfo=datetime.timezone(datetime.timedelta(days=-1, seconds=64800)))
  """
  if tz == "Z":
    tzinfo = UTC
  else:
    sign = -1 if tz[0] == "-" else 1
    digits = tz[1:].replace(":", "")
    offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    tzinfo = timezone(sign * offset)
  micro = int((frac or "0")[:6].ljust(6, "0"))
  y, mo, d = (int(x) for x in date.split("-"))
  h, mi, s = (int(x) for x in time.split(":"))
  return datetime(y, mo, d, h, mi, s, micro, tzinfo=tzinfo)


def parse_line(line: str, signatures: tuple[Signature, ...]) -> Record | None:
  """Parse one ``--timestamps`` line; None when it has no timestamp.

  Args:
    line (str): One log line, with or without its line ending.
    signatures (tuple[Signature, ...]): ``line_signatures`` of the
      daemon's table; they set ``kind`` and ``sig_ids``.

  Returns:
    Record | None: The record, or None for a line without a leading
    RFC 3339 timestamp.

  Examples:
    >>> from smoke_core.signature import line as row
    >>> sigs = line_signatures([row("SE", "stage_enter", "stage_enter", "#")])
    >>> r = parse_line(
    ...   "2026-11-30T13:30:38.35-06:00 [sync_timedb:thread:day-close] "
    ...   "queue_orchestrator day_close stage_enter day=2026-11-27 stage=seal",
    ...   sigs,
    ... )
    >>> (r.role, r.kind, r.tokens["stage"])
    ('day-close', 'stage_enter', 'seal')
  """
  raw = line.rstrip("\r\n")
  m = _TS_RE.match(raw)
  if m is None:
    return None
  ts = parse_timestamp(m["date"], m["time"], m["frac"], m["tz"])
  rest = m["rest"] or ""
  script = role = None
  p = _PREFIX_RE.match(rest)
  if p is not None:
    script, role, rest = p["script"], p["role"], p["msg"]
    if role is not None and role.startswith("thread:"):
      role = role[len("thread:") :]
  message = rest
  body = message
  action = _ACTION_RE.match(body)
  if action is not None:
    body = body[action.end() :]
  lv = _LEVEL_RE.match(body)
  level = _LEVELS[lv["level"]] if lv is not None else None
  tokens: dict[str, str] = {}
  for t in _TOKEN_RE.finditer(body):
    tokens.setdefault(t["key"], t["val"])
  if action is not None:
    tokens["action_required"] = action["kind"]
  sig_ids: list[str] = []
  kind = None
  for sig in signatures:
    if sig.literal in message and sig.pattern.search(message):
      sig_ids.append(sig.id)
      kind = kind or sig.kind
  if kind in (None, "other") and level in ("error", "warn"):
    kind = level
  return Record(
    ts=ts,
    role=role,
    kind=kind or "other",
    message=message,
    tokens=tokens,
    raw=raw,
    script=script,
    level=level,
    sig_ids=tuple(sig_ids),
  )


def parse_lines(
  lines: Iterable[str],
  signatures: tuple[Signature, ...],
  *,
  unparsed: list[str] | None = None,
) -> list[Record]:
  """Parse ``podman logs --timestamps`` lines into records, in input order.

  Args:
    lines (Iterable[str]): Log lines (a file object works).
    signatures (tuple[Signature, ...]): ``line_signatures`` of the
      daemon's table.
    unparsed (list[str] | None): When given, every line without a leading
      timestamp is appended here (stripped of its line ending) instead of
      being dropped silently; blank lines are ignored.

  Returns:
    list[Record]: One record per timestamped line.

  Examples:
    >>> rs = parse_lines(
    ...   [
    ...     "2026-11-30T13:30:38Z [sync_timedb:main] queue_orchestrator "
    ...     "census ingest=0/0 total_completed=5",
    ...     "no timestamp here",
    ...   ],
    ...   (),
    ... )
    >>> [(r.kind, r.tokens["total_completed"]) for r in rs]
    [('other', '5')]
  """
  out: list[Record] = []
  for raw in lines:
    rec = parse_line(raw, signatures)
    if rec is not None:
      out.append(rec)
    elif unparsed is not None and raw.strip():
      unparsed.append(raw.rstrip("\r\n"))
  return out


def parse_file(
  path: str | Path,
  signatures: tuple[Signature, ...],
  *,
  unparsed: list[str] | None = None,
) -> list[Record]:
  """Parse a captured log file; undecodable bytes become U+FFFD.

  Args:
    path (str | Path): Log file (``<tier>/pipeline.log``).
    signatures (tuple[Signature, ...]): ``line_signatures`` of the
      daemon's table.
    unparsed (list[str] | None): Collects lines without a timestamp, as in
      ``parse_lines``.

  Returns:
    list[Record]: Parsed records.

  Examples:
    >>> parse_file("/dev/null", ())
    []
  """
  with open(path, encoding="utf-8", errors="replace", newline="") as fh:
    return parse_lines(fh, signatures, unparsed=unparsed)


def daemon_records(records: Iterable[Record], script: str) -> list[Record]:
  """Keep one daemon's lines: its prefix, or a prefix-less line naming it.

  Other daemons in the pipeline container log with their own
  ``[script:role]`` prefix; stdlib ``logging`` lines carry the module path
  (``ERROR:hpcperfstats.dbload.lib.sync_timedb_codon_bridge:...``);
  traceback continuation lines name no module and are dropped.

  Args:
    records (Iterable[Record]): Parsed log records.
    script (str): Log script prefix (``DaemonProfile.name``).

  Returns:
    list[Record]: Records of ``[<script>:...]`` lines and prefix-less lines
    that mention ``script``.

  Examples:
    >>> rs = parse_lines(
    ...   [
    ...     "2026-11-30T13:30:38Z [listend:main] a",
    ...     "2026-11-30T13:30:39Z [sync_timedb:main] b",
    ...   ],
    ...   (),
    ... )
    >>> [r.message for r in daemon_records(rs, "listend")]
    ['a']
  """
  return [
    r
    for r in records
    if r.script == script or (r.script is None and script in r.message)
  ]

"""
Management command: delete ``host_data`` rows that live ingest wrote 6 h early.

listend's live DB ingest on hpcperfstats04 stored each sample at its true
time minus 21600 s: the Codon line batch built naive local datetimes in a
container running in CST, and every writer reads a naive datetime as UTC.
sync_timedb later ingested the same samples at their true times, so every
such phantom row has a twin exactly ``--shift-seconds`` later with the same
host, type, event, dev and value. This command deletes only rows that have
that twin; a row without one (its file not ingested yet, or a real sample)
stays and is reported as unmatched.

Work runs one host and one hour at a time, with literal time bounds on both
the row and its twin so TimescaleDB excludes every other chunk at plan time.
The default is a dry run that prints counts. ``--apply`` deletes in one
transaction per host-hour, rolls back when the deleted count differs from
the count matched in the same transaction, and stamps ``metrics_dirty_at``
on the jobs on that host whose window overlaps a purged hour, so
``update_metrics`` recomputes them (not jobs shorter than
``METRICS_MIN_RUNTIME_S``, which it never lists). Re-running is safe: the
twin rule matches nothing once the phantoms are gone.

PostgreSQL 18 migration: a DELETE moves the PG15 chunk signature, so the
next ``scripts/pg18_host_data_chunk_copy.py --changed-only`` pass re-copies
those chunks whole and PG18 loses the phantoms too. Run this before D1 or
after cutover, never between D1 and D3.

Attributes:
  _NO_TIMEOUT_SQL: Disables the statement timeout for one transaction.
  _DML_DECOMPRESS_SQL: Lifts Timescale's cap on rows decompressed by DML.
  _ROWS_SQL: Rows of one host-hour.
  _TWIN_WHERE: Row filter plus the twin ``EXISTS`` (literal twin window).
  _MATCH_SQL: Count of one host-hour's rows that have a twin.
  _DELETE_SQL: Delete of the same rows.
  _MAX_WINDOW: Longest window one run accepts.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, NamedTuple

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connection, transaction
from django.utils import timezone

_NO_TIMEOUT_SQL = "SET LOCAL statement_timeout = 0"
_DML_DECOMPRESS_SQL = (
  "SET LOCAL timescaledb.max_tuples_decompressed_per_dml_transaction = 0"
)
_ROWS_SQL = (
  "SELECT count(*) FROM host_data WHERE host = %s AND time >= %s AND time < %s"
)
_TWIN_WHERE = (
  "p.host = %s AND p.time >= %s AND p.time < %s AND EXISTS (SELECT 1 "
  "FROM host_data r WHERE r.host = %s AND r.time >= %s AND r.time < %s "
  "AND r.time = p.time + %s AND r.type = p.type AND r.event = p.event "
  "AND r.dev IS NOT DISTINCT FROM p.dev "
  "AND r.value IS NOT DISTINCT FROM p.value)"
)
_MATCH_SQL = f"SELECT count(*) FROM host_data p WHERE {_TWIN_WHERE}"
_DELETE_SQL = f"DELETE FROM host_data p WHERE {_TWIN_WHERE}"
_MAX_WINDOW = dt.timedelta(days=7)


class HostResult(NamedTuple):
  """Counts for one host over the whole window.

  Subclasses ``typing.NamedTuple``, the standard immutable record base; this
  class only names the fields.

  Attributes:
    host: ``host_data.host``.
    rows: Rows in the window.
    matched: Rows with a twin ``--shift-seconds`` later.
    deleted: Rows deleted (0 on a dry run).
    first: Start of the first hour with a match, or ``None``.
    last: End of the last hour with a match, or ``None``.
  """

  host: str
  rows: int
  matched: int
  deleted: int
  first: dt.datetime | None
  last: dt.datetime | None


def _parse_time(value: str, flag: str) -> dt.datetime:
  """Parse an ISO time for ``flag``; a naive time is UTC.

  Args:
    value (str): ISO-8601 date or date-time.
    flag (str): Option name for the error message.

  Returns:
    dt.datetime: Timezone-aware time in UTC.

  Raises:
    CommandError: When ``value`` is not an ISO date or date-time.

  Examples:
    >>> _parse_time("2026-12-17T22:00", "--start").isoformat()
    '2026-12-17T22:00:00+00:00'
  """
  try:
    when = dt.datetime.fromisoformat(value)
  except ValueError as exc:
    raise CommandError(f"{flag}: expected an ISO time, got {value!r}") from exc
  if when.tzinfo is None:
    when = when.replace(tzinfo=dt.UTC)
  return when.astimezone(dt.UTC)


def _hours(
  start: dt.datetime, end: dt.datetime
) -> Iterator[tuple[dt.datetime, dt.datetime]]:
  """Yield hour-long ``[a, b)`` slices from ``start`` up to ``end``.

  Args:
    start (dt.datetime): First instant (included).
    end (dt.datetime): Last instant (excluded); the final slice ends there.

  Yields:
    tuple[dt.datetime, dt.datetime]: Consecutive slices.

  Examples:
    >>> t = dt.datetime(2026, 12, 17, 22, 54, tzinfo=dt.UTC)
    >>> [b.minute for _a, b in _hours(t, t + dt.timedelta(minutes=90))]
    [54, 24]
  """
  step = dt.timedelta(hours=1)
  cur = start
  while cur < end:
    yield cur, min(cur + step, end)
    cur += step


def _twin_params(
  host: str, a: dt.datetime, b: dt.datetime, shift: dt.timedelta
) -> list[Any]:
  """Return the parameters of ``_MATCH_SQL`` / ``_DELETE_SQL``.

  Args:
    host (str): ``host_data.host``.
    a (dt.datetime): Slice start (inclusive).
    b (dt.datetime): Slice end (exclusive).
    shift (dt.timedelta): Offset from a phantom row to its twin.

  Returns:
    list[Any]: Host and bounds of the row, then of the twin, then the shift.

  Examples:
    >>> t = dt.datetime(2026, 12, 18, tzinfo=dt.UTC)
    >>> h = dt.timedelta(hours=1)
    >>> p = _twin_params("h", t, t + h, 6 * h)
    >>> p[4].hour, p[6] == 6 * h
    (6, True)
  """
  return [host, a, b, host, a + shift, b + shift, shift]


def _merge_host_names(
  recent: set[str], job_hosts: set[str]
) -> tuple[list[str], int]:
  """Merge recent FQDNs with job ``host_list`` names into FQDNs.

  ``host_list`` often holds short names (``c101-001``) while ``host_data``
  stores FQDNs, so a short name gets the domain suffix most FQDNs share; a
  short name that maps to no real host only costs empty hourly queries.

  Args:
    recent (set[str]): FQDNs from the Valkey recent-host inventory.
    job_hosts (set[str]): ``host_list`` entries of jobs in the window.

  Returns:
    tuple[list[str], int]: Sorted FQDNs, and the count of short names left
    out because no FQDN gave a suffix.

  Examples:
    >>> _merge_host_names({"a.x.org"}, {"b", "c.x.org"})
    (['a.x.org', 'b.x.org', 'c.x.org'], 0)
    >>> _merge_host_names(set(), {"b"})
    ([], 1)
  """
  fqdns = recent | {h for h in job_hosts if "." in h}
  short = {h for h in job_hosts if "." not in h}
  suffixes = Counter(h.split(".", 1)[1] for h in fqdns)
  if not suffixes:
    return sorted(fqdns), len(short)
  suffix = suffixes.most_common(1)[0][0]
  return sorted(fqdns | {f"{h}.{suffix}" for h in short}), 0


def _discover_hosts(
  start: dt.datetime, end: dt.datetime
) -> tuple[list[str], str]:
  """Return FQDNs that may hold phantom rows in ``[start, end)``.

  Union of the Valkey ``recent_host:*`` inventory (hosts listend saw
  recently) and the ``host_list`` names of jobs overlapping the window,
  merged by ``_merge_host_names``. Neither source reads ``host_data``.

  Args:
    start (dt.datetime): Window start.
    end (dt.datetime): Window end.

  Returns:
    tuple[list[str], str]: Sorted distinct FQDNs, and a note with the
    per-source counts for the first output line.

  Examples:
    >>> _discover_hosts(start, end)  # doctest: +SKIP
    (['c101-001.example.org'], 'recent=1 job_hosts=1 short_unresolved=0')
  """
  from hpcperfstats.site.lib.machine.host_data_latest import (
    list_recent_host_fqdns_from_valkey,
  )
  from hpcperfstats.site.lib.machine.models import job_data

  recent = set(list_recent_host_fqdns_from_valkey())
  job_hosts: set[str] = set()
  lists = job_data.objects.filter(
    start_time__lt=end, end_time__gt=start
  ).values_list("host_list", flat=True)
  for host_list in lists:
    job_hosts.update(host_list or [])
  hosts, unresolved = _merge_host_names(recent, job_hosts)
  note = (
    f"recent={len(recent)} job_hosts={len(job_hosts)} "
    f"short_unresolved={unresolved}"
  )
  return hosts, note


class Command(BaseCommand):
  """Delete phantom ``host_data`` rows that have a real twin later.

  Subclasses Django ``BaseCommand``, the framework entry for ``manage.py``
  commands (argument parsing, ``handle`` dispatch, stdout/stderr). This
  subclass adds the per-host, per-hour twin match and delete, a thread pool
  over hosts, and the dirty stamp on affected jobs. Requires PostgreSQL.

  Invoke: ``manage.py purge_tz_shifted_live_rows --start 2026-12-17T22:54
  --end 2026-12-18T16:00 --host <FQDN>`` (dry run of one host), then the
  same without ``--host`` and with ``--apply``.
  """

  help = (
    "Delete host_data rows that listend live ingest wrote --shift-seconds "
    "early: only rows with a twin (same host, type, event, dev, value) "
    "exactly --shift-seconds later. Dry run unless --apply. On a PG18 "
    "migration site run it before D1 or after cutover, never between D1 "
    "and D3."
  )

  def add_arguments(self, parser: Any) -> None:
    """Declare the command-line options (override of ``BaseCommand``).

    ``BaseCommand.add_arguments`` is the hook Django calls to let a command
    extend its ``argparse`` parser.

    Args:
      parser (Any): The ``argparse`` parser Django built for this command.

    Returns:
      None

    Examples:
      >>> # manage.py purge_tz_shifted_live_rows --help
      >>> Command().add_arguments  # doctest: +SKIP
    """
    parser.add_argument(
      "--start", required=True, help="First phantom time, ISO (naive = UTC)."
    )
    parser.add_argument(
      "--end",
      required=True,
      help="End of the phantom window (excluded), ISO (naive = UTC).",
    )
    parser.add_argument(
      "--host",
      action="append",
      default=[],
      help="Limit to this host FQDN (repeat). Default: Valkey recent hosts "
      "plus the hosts of jobs overlapping the window (short names get the "
      "common FQDN suffix); the first line counts each source.",
    )
    parser.add_argument(
      "--shift-seconds",
      type=int,
      default=21600,
      help="Offset from a phantom row to its twin (default 21600).",
    )
    parser.add_argument(
      "--apply", action="store_true", help="Delete (default: dry run)."
    )
    parser.add_argument("--workers", type=int, default=2)

  def handle(self, *args: Any, **options: Any) -> None:
    """Run the dry run or the purge (override of ``BaseCommand.handle``).

    ``BaseCommand.handle`` is the hook Django calls after parsing options.

    Args:
      *args (Any): Unused; Django may pass positional leftovers.
      **options (Any): Parsed options: ``start``, ``end``, ``host``,
        ``shift_seconds``, ``apply``, ``workers`` and ``verbosity`` (2 or
        more prints one line per host-hour).

    Returns:
      None

    Raises:
      CommandError: When the database is not PostgreSQL, the window is
        empty, reversed or longer than ``_MAX_WINDOW``, the shift is not
        positive, no host is found, or a DELETE removes a different row
        count than matched (that host-hour is rolled back).

    Examples:
      >>> # manage.py purge_tz_shifted_live_rows --start ... --end ...
      >>> Command().handle(start="2026-12-17T22:54")  # doctest: +SKIP
    """
    if connection.vendor != "postgresql":
      raise CommandError("This command requires PostgreSQL.")
    start = _parse_time(options["start"], "--start")
    end = _parse_time(options["end"], "--end")
    if end <= start:
      raise CommandError("--end must be after --start")
    if end - start > _MAX_WINDOW:
      raise CommandError(f"window longer than {_MAX_WINDOW}; split the run")
    if int(options["shift_seconds"]) <= 0:
      raise CommandError("--shift-seconds must be positive")
    shift = dt.timedelta(seconds=int(options["shift_seconds"]))
    hosts, source = sorted(set(options["host"])), "source=--host"
    if not hosts:
      hosts, source = _discover_hosts(start, end)
    if not hosts:
      raise CommandError(f"no hosts found ({source}); pass --host")
    apply = bool(options["apply"])
    hourly = int(options.get("verbosity", 1)) >= 2
    self.stdout.write(
      f"{'APPLY' if apply else 'DRY RUN'} hosts={len(hosts)} {source} "
      f"window={start.isoformat()}..{end.isoformat()} "
      f"shift_s={int(shift.total_seconds())}"
    )
    totals = {"rows": 0, "matched": 0, "deleted": 0, "jobs_dirty": 0}
    with ThreadPoolExecutor(max_workers=max(1, options["workers"])) as pool:
      futures = [
        pool.submit(self._run_host, h, start, end, shift, apply, hourly)
        for h in hosts
      ]
      for fut in as_completed(futures):
        res = fut.result()
        jobs = self._mark_jobs(res, apply)
        totals["rows"] += res.rows
        totals["matched"] += res.matched
        totals["deleted"] += res.deleted
        totals["jobs_dirty"] += jobs
        self.stdout.write(
          f"purge_tz host={res.host} rows={res.rows} matched={res.matched} "
          f"unmatched={res.rows - res.matched} deleted={res.deleted} "
          f"jobs_dirty={jobs}"
        )
    self.stdout.write(
      "TOTAL " + " ".join(f"{k}={v}" for k, v in totals.items())
    )

  def _run_host(
    self,
    host: str,
    start: dt.datetime,
    end: dt.datetime,
    shift: dt.timedelta,
    apply: bool,
    hourly: bool,
  ) -> HostResult:
    """Count (and with ``apply`` delete) one host's phantoms hour by hour.

    Each hour runs in its own transaction on this worker thread's
    connection, closed at the end.

    Args:
      host (str): ``host_data.host``.
      start (dt.datetime): Window start.
      end (dt.datetime): Window end (excluded).
      shift (dt.timedelta): Offset from a phantom row to its twin.
      apply (bool): Delete when true, count only when false.
      hourly (bool): Print one line per hour.

    Returns:
      HostResult: Counts and the span of hours with a match.

    Raises:
      CommandError: When a DELETE removes a different number of rows than
        it matched (the hour rolls back).

    Examples:
      >>> Command()._run_host("h", s, e, sh, False, False)  # doctest: +SKIP
    """
    close_old_connections()
    rows = matched = deleted = 0
    first = last = None
    try:
      for a, b in _hours(start, end):
        params = _twin_params(host, a, b, shift)
        d = 0
        with transaction.atomic(), connection.cursor() as cursor:
          cursor.execute(_NO_TIMEOUT_SQL)
          cursor.execute(_ROWS_SQL, [host, a, b])
          (n,) = cursor.fetchone()
          cursor.execute(_MATCH_SQL, params)
          (m,) = cursor.fetchone()
          if apply and m:
            cursor.execute(_DML_DECOMPRESS_SQL)
            cursor.execute(_DELETE_SQL, params)
            d = cursor.rowcount
            if d != m:
              raise CommandError(
                f"host={host} hour={a:%Y-%m-%d %H:%M}: deleted {d} rows, "
                f"matched {m}"
              )
        rows, matched, deleted = rows + n, matched + m, deleted + d
        if m:
          first, last = first or a, b
        if hourly:
          self.stdout.write(
            f"purge_tz hour host={host} start={a.isoformat()} rows={n} "
            f"matched={m} deleted={d}"
          )
    finally:
      connection.close()
    return HostResult(host, rows, matched, deleted, first, last)

  def _mark_jobs(self, res: HostResult, apply: bool) -> int:
    """Stamp (or count) jobs on ``res.host`` overlapping its matched hours.

    ``host_list`` may hold the FQDN or the short name, so both are matched.
    A dry run counts the jobs it would stamp.

    Args:
      res (HostResult): One host's result.
      apply (bool): Stamp when true (only after rows were deleted).

    Returns:
      int: Jobs stamped, or jobs that would be stamped on a dry run.

    Examples:
      >>> Command()._mark_jobs(HostResult("h", 0, 0, 0, None, None), True)
      0
    """
    if res.first is None:
      return 0
    from hpcperfstats.site.lib.machine.cache_utils import METRICS_MIN_RUNTIME_S
    from hpcperfstats.site.lib.machine.models import job_data

    jobs = job_data.objects.filter(
      host_list__overlap=[res.host, res.host.split(".")[0]],
      start_time__lt=res.last,
      end_time__gt=res.first,
    ).exclude(runtime__lt=METRICS_MIN_RUNTIME_S)
    if not apply:
      return jobs.count()
    if not res.deleted:
      return 0
    return jobs.update(metrics_dirty_at=timezone.now())

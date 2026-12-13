"""
Run sacct for a date range and either POST to the API or write daily .txt files.

Attributes:
  DEFAULT_SACCT: The sacct executable run when ``--sacct`` is not given.
  SACCT_FIELDS: The ``sacct -o`` field list (the accounting file columns).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

from dateutil.parser import parse

from .api_client import ApiClient
from .api_key_cache import (
  api_key_help_url,
  resolve_api_key,
  save_cached_api_key,
)
from .config import get_api_base_url


def _daterange(start_date: datetime, end_date: datetime) -> Iterator[Any]:
  """
  Yield each calendar day from start_date through end_date, both included.

  Args:
    start_date (datetime): First day to yield.
    end_date (datetime): Last day to yield.

  Yields:
    datetime: One datetime per day in the range (time-of-day preserved
      from ``start_date``).

  Examples:
    >>> from datetime import datetime
    >>> start = datetime(2024, 1, 1)
    >>> end = datetime(2024, 1, 2)
    >>> [d.strftime("%Y-%m-%d") for d in _daterange(start, end)]
    ['2024-01-01', '2024-01-02']
  """
  days = int((end_date - start_date).days) + 1
  for n in range(max(0, days)):
    yield start_date + timedelta(n)


DEFAULT_SACCT = "/bin/sacct"

SACCT_FIELDS = (
  "jobid,jobidraw,cluster,partition,qos,account,group,gid,user,uid,"
  "submit,eligible,start,end,elapsed,exitcode,state,nnodes,ncpus,reqcpus,"
  "reqmem,reqtres,alloctres,timelimit,nodelist,jobname"
)


def run_sacct_for_date(single_date: Any, sacct: str = DEFAULT_SACCT) -> Any:
  """
  Run sacct for a single day; return (date_str, stdout_bytes or None on failure).

  Args:
    single_date (Any): Single date passed to this helper.
    sacct (str): Path of the sacct executable.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> run_sacct_for_date(None)  # doctest: +SKIP
  """
  start_str = single_date.strftime("%Y-%m-%d")
  end_date = single_date + timedelta(1)
  end_str = end_date.strftime("%Y-%m-%d")
  cmd = [
    sacct,
    "-a",
    "-s",
    "CANCELLED,COMPLETED,FAILED,NODE_FAIL,PREEMPTED,TIMEOUT,OUT_OF_MEMORY",
    "-P",
    "-X",
    "-S",
    start_str,
    "-E",
    end_str,
    "-o",
    SACCT_FIELDS,
  ]
  env = os.environ.copy()
  env["TZ"] = "UTC"
  result = subprocess.run(
    cmd,
    capture_output=True,
    text=False,
    timeout=3600,
    env=env,
  )
  if result.returncode != 0:
    return start_str, None
  return start_str, result.stdout


def sacct_body_has_job_rows(body: str) -> bool:
  """
  True when sacct -P text has at least one job row after the header.

  Empty output or header-only (no jobs that day) returns False.

  Args:
    body (str): String for body.

  Returns:
    bool: True or False for this check.

  Examples:
    >>> sacct_body_has_job_rows("x")  # doctest: +SKIP
  """
  lines = [ln for ln in body.splitlines() if ln.strip()]
  return len(lines) >= 2


def write_accounting_daily_file(outdir: str, date_str: str, body: str) -> str:
  """
  Write pipe-delimited sacct body to ``{outdir}/{date_str}.txt``.

  Matches the ``YYYY-MM-DD.txt`` naming of the sacct ingest API
  (``persist_accounting_daily_file``). Uses a temp file + ``os.replace`` for
  an atomic overwrite.

  Args:
    outdir (str): String for outdir.
    date_str (str): String for date str.
    body (str): String for body.

  Returns:
    str: The final path written.

  Examples:
    >>> write_accounting_daily_file("x", "x", "x")  # doctest: +SKIP
  """
  path = os.path.join(outdir, f"{date_str}.txt")
  tmp_path = f"{path}.tmp"
  with open(tmp_path, "w", encoding="utf-8") as fh:
    fh.write(body)
  os.replace(tmp_path, path)
  return path


def send_to_api(base_url: Any, api_key: Any, date_str: Any, body: Any) -> Any:
  """
  POST sacct output to the ingest endpoint. Return (success, message).

  ``ApiClient.post_text`` re-POSTs one same-origin redirect itself, because
  requests turns a redirected POST into a GET that the ingest view rejects
  with 405.

  Args:
    base_url (Any): Base url passed to this helper.
    api_key (Any): Api key passed to this helper.
    date_str (Any): Date str passed to this helper.
    body (Any): Pipe-delimited ``sacct -P`` text for that day.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> send_to_api(None, None, None, None)  # doctest: +SKIP
  """
  client = ApiClient(
    base_url=base_url, api_key=api_key, verify_tls=True, timeout=300
  )
  result = client.post_text(
    f"sacct/ingest/?date={date_str}", body=body, timeout=300
  )
  if not result.ok:
    error = result.error or "request failed"
    if result.status_code:
      return False, f"HTTP {result.status_code}: {error}"
    return False, error
  if not isinstance(result.data, dict):
    return False, "Invalid JSON: expected object payload"
  return True, result.data.get("inserted", 0)


def _parse_date_range(args: Any) -> Any:
  """
  Internal helper to parse the date range.

  Args:
    args (Any): Args passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _parse_date_range(None)  # doctest: +SKIP
  """
  try:
    start_date = parse(args.start_date) if args.start_date else datetime.now()
  except Exception:
    start_date = datetime.now()

  try:
    # Inclusive CLI range: omit end_date -> same calendar day as start.
    end_date = parse(args.end_date) if args.end_date else start_date
  except Exception:
    end_date = start_date
  return start_date, end_date


def _run_file_mode(
  file_dir: str,
  start_date: datetime,
  end_date: datetime,
  sacct: str,
) -> int:
  """
  Write each day's sacct output to ``file_dir``; a failed day does not stop
  the others.

  Args:
    file_dir (str): String for file dir.
    start_date (datetime): Start date.
    end_date (datetime): End date.
    sacct (str): Path of the sacct executable.

  Returns:
    int: Number of days whose sacct run failed.

  Examples:
    >>> _run_file_mode("x", None, None)  # doctest: +SKIP
  """
  if not os.path.isdir(file_dir):
    print(
      f"Error: -f path is not a directory: {file_dir}",
      file=sys.stderr,
    )
    sys.exit(1)

  failed = 0
  for single_date in _daterange(start_date, end_date):
    date_str, output = run_sacct_for_date(single_date, sacct)
    if output is None:
      print(f"Warning: sacct failed for {date_str}", file=sys.stderr)
      failed += 1
      continue
    body = output.decode("utf-8", errors="replace")
    if not sacct_body_has_job_rows(body):
      print(f"{date_str}: no jobs; skipped")
      continue
    path = write_accounting_daily_file(file_dir, date_str, body)
    print(f"{date_str}: wrote {path}")
  return failed


def _run_api_mode(
  args: Any, api_key: str | None, start_date: datetime, end_date: datetime
) -> int:
  """
  POST each day's sacct output to the ingest API; a failed day does not
  stop the others.

  Args:
    args (Any): Parsed CLI arguments (``api_key``, ``sacct``).
    api_key (str | None): Key read from stdin, or None to take
      ``--api-key`` or the cached key.
    start_date (datetime): Start date.
    end_date (datetime): End date.

  Returns:
    int: Number of days whose sacct run or ingest POST failed.

  Examples:
    >>> _run_api_mode(None, None, None)  # doctest: +SKIP
  """
  base_url = get_api_base_url(default=None)
  if not base_url:
    print(
      "Error: API base URL not set. Set [API] base_url in "
      "HPCPERFSTATS_TOOLS_INI to point to your INI file with [API] base_url set.",
      file=sys.stderr,
    )
    sys.exit(1)

  source = "stdin"
  if api_key is None:
    api_key, source = resolve_api_key(base_url, args.api_key, False)
  uncached_key = source == "argument"
  if not api_key:
    help_url = api_key_help_url(base_url)
    print(
      f"No API key found. Create one at this browsable page:\n  {help_url}\n"
      "Then run this command again with --api-key (it will be cached for future use).",
      file=sys.stderr,
    )
    sys.exit(1)

  failed = 0
  for single_date in _daterange(start_date, end_date):
    date_str, output = run_sacct_for_date(single_date, args.sacct)
    if output is None:
      print(f"Warning: sacct failed for {date_str}", file=sys.stderr)
      failed += 1
      continue
    body = output.decode("utf-8", errors="replace")
    if not sacct_body_has_job_rows(body):
      print(f"{date_str}: no jobs; skipped")
      continue
    ok, msg = send_to_api(base_url, api_key, date_str, body)
    if ok:
      # Cache --api-key only once the API has accepted it.
      if uncached_key:
        save_cached_api_key(base_url, api_key)
        uncached_key = False
      print(f"{date_str}: ingested {msg} new job(s)")
    else:
      print(f"{date_str}: ingest failed: {msg}", file=sys.stderr)
      failed += 1
  return failed


def main(argv: list[str] | None = None) -> int:
  """
  Run this module's command-line entrypoint.

  Args:
    argv (Optional[list[str]]): Argv, or None when absent.

  Returns:
    int: 0 when every day succeeded (or had no jobs), 1 when any day's
    sacct run or ingest failed.

  Examples:
    >>> main(None)  # doctest: +SKIP
  """
  parser = argparse.ArgumentParser(
    description=(
      "Run sacct for a date range and either POST to the HPCPerfStats API "
      "or write daily YYYY-MM-DD.txt files (-f)."
    ),
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog="""
Modes (mutually exclusive):
  API mode (default)  POST each day's sacct output to sacct/ingest/.
                      Requires [API] base_url and --api-key (or a cached key).
  -f DIR              Write DIR/YYYY-MM-DD.txt locally (same format as the
                      ingest API / sync_acct). DIR must already exist.
                      Do not combine with --api-key or --api-key-stdin.

Environment variables:
  HPCPERFSTATS_TOOLS_INI  Path to INI file with [API] base_url. Required for
                         API mode only.

Files:
  ~/.hpcperfstats-api  Cached API keys per API base URL. Written after the first
                       ingest that accepts --api-key. A key read with
                       --api-key-stdin is never cached.

Exit status:
  0 when every day succeeded or had no jobs; 1 when any day's sacct run or
  ingest failed (the other days are still processed) or setup failed; 2 on
  a usage error.
""",
  )
  parser.add_argument(
    "start_date",
    nargs="?",
    default=None,
    help="Start date (YYYY-MM-DD or parseable). Default: today.",
  )
  parser.add_argument(
    "end_date",
    nargs="?",
    default=None,
    help="End date (inclusive). Default: start_date (same day).",
  )
  mode = parser.add_mutually_exclusive_group()
  mode.add_argument(
    "-f",
    metavar="DIR",
    dest="file_dir",
    help="Write daily YYYY-MM-DD.txt files to DIR instead of POSTing to the API. "
    "DIR must already exist. Mutually exclusive with --api-key.",
  )
  mode.add_argument(
    "--api-key",
    help="API key for authenticating to the HPCPerfStats REST API. "
    "If omitted in API mode, a cached key in ~/.hpcperfstats-api is used when present. "
    "Mutually exclusive with -f.",
  )
  mode.add_argument(
    "--api-key-stdin",
    action="store_true",
    help="Read the API key from the first line of stdin (kept out of argv "
    "and never cached). Mutually exclusive with -f and --api-key.",
  )
  parser.add_argument(
    "--sacct",
    metavar="PATH",
    default=DEFAULT_SACCT,
    help="The sacct executable to run (default: %(default)s).",
  )
  args = parser.parse_args(argv)
  stdin_key = None
  if args.api_key_stdin:
    try:
      stdin_key, _source = resolve_api_key("", None, True)
    except ValueError as exc:
      parser.error(str(exc))

  start_date, end_date = _parse_date_range(args)

  if args.file_dir is not None:
    failed = _run_file_mode(args.file_dir, start_date, end_date, args.sacct)
  else:
    failed = _run_api_mode(args, stdin_key, start_date, end_date)
  return 1 if failed else 0


if __name__ == "__main__":
  raise SystemExit(main())

#!/usr/bin/env python
"""
Text CLI summary for a single Slurm job.

Attributes:
  BAR_WIDTH: Width of the utilization bars in characters.
  _SHOWN_ABOVE_METRICS: Metrics the utilization lines already show (the
    GPU sum and count only as the per-GPU value), left out of Selected
    Metrics.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from typing import Any

from .api_client import ApiClient
from .api_key_cache import (
  api_key_help_url,
  resolve_api_key,
  save_cached_api_key,
)
from .config import get_api_base_url

BAR_WIDTH = 60
_SHOWN_ABOVE_METRICS = frozenset(
  {
    "avg_cpuusage",
    "avg_gpuutil",
    "mem_hwm",
    "detail_gpu_util_mean",
    "detail_gpu_count",
  }
)


def _format_timedelta(seconds: float | None) -> str:
  """
  Return human-readable D-HH:MM:SS for a seconds value.

  Args:
    seconds (Optional[float]): Seconds, or None when absent.

  Returns:
    str: str produced by this call.

  Examples:
    >>> _format_timedelta(None)  # doctest: +SKIP
  """
  if seconds is None:
    return "N/A"
  try:
    total = int(seconds)
  except TypeError, ValueError, OverflowError:
    return "N/A"
  if total < 0:
    total = 0
  td = timedelta(seconds=total)
  days = td.days
  hours, rem = divmod(td.seconds, 3600)
  minutes, secs = divmod(rem, 60)
  if days:
    return f"{days}-{hours:02d}:{minutes:02d}:{secs:02d}"
  return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _bar(percentage: float | None) -> str:
  """
  Return an ASCII bar for a 0-100 percentage.

  Args:
    percentage (Optional[float]): Percentage, or None when absent.

  Returns:
    str: str produced by this call.

  Examples:
    >>> _bar(None)  # doctest: +SKIP
  """
  if percentage is None:
    return "[no data]".ljust(BAR_WIDTH + 7)
  try:
    pct = float(percentage)
  except TypeError, ValueError:
    return "[no data]".ljust(BAR_WIDTH + 7)
  pct = max(0.0, min(pct, 100.0))
  filled = round(BAR_WIDTH * pct / 100.0)
  bar = "|" * filled + " " * (BAR_WIDTH - filled)
  return f"[{bar} {pct:3.0f}%]"


def _compute_metrics(
  job_data: dict[str, object],
  metrics_list: Any,
) -> dict[str, object]:
  """
  Collect selected metrics and useful aggregates for a job.

  Args:
    job_data (Dict[str, object]): Mapping for job data.
    metrics_list (Any): Metrics list passed to this helper.

  Returns:
    Dict[str, object]: Dict[str, object] produced by this call.

  Examples:
    >>> _compute_metrics({}, None)  # doctest: +SKIP
  """
  metrics_by_name = {m["metric"]: m for m in metrics_list if m.get("metric")}

  cpu_util_pct: float | None = None
  ncores = job_data.get("ncores") or 0
  if "avg_cpuusage" in metrics_by_name and ncores:
    value = metrics_by_name["avg_cpuusage"].get("value") or 0.0
    try:
      cpu_util_pct = 100.0 * float(value) / float(ncores)
    except TypeError, ValueError, ZeroDivisionError:
      cpu_util_pct = None

  # The stored GPU utilization is the per-GPU mean summed over the job's
  # GPUs; the API hides avg_gpuutil when it equals detail_gpu_util_mean.
  gpu_row = (
    metrics_by_name.get("detail_gpu_util_mean")
    or metrics_by_name.get("avg_gpuutil")
    or {}
  )
  gpu_count = (metrics_by_name.get("detail_gpu_count") or {}).get("value")
  try:
    gpu_util_pct = (
      float(gpu_row.get("value")) / float(gpu_count)
      if gpu_count is not None and float(gpu_count) > 0
      else None
    )
  except TypeError, ValueError:
    gpu_util_pct = None

  mem_hwm_gib: float | None = None
  if "mem_hwm" in metrics_by_name:
    try:
      mem_hwm_gib = float(metrics_by_name["mem_hwm"].get("value"))
    except TypeError, ValueError:
      mem_hwm_gib = None

  return {
    "cpu_util_pct": cpu_util_pct,
    "gpu_util_pct": gpu_util_pct,
    "mem_hwm_gib": mem_hwm_gib,
    "metrics_by_name": metrics_by_name,
  }


def _get_json(
  client: ApiClient,
  base_url: str,
  path: str,
) -> tuple[dict[str, object] | None, int]:
  """
  GET path and print a user-facing message for any failure.

  Failure output never echoes the client's API key.

  Args:
    client (ApiClient): Client.
    base_url (str): String for base url.
    path (str): String for path.

  Returns:
    Tuple[Optional[Dict[str, object]], int]: Tuple[Optional[Dict[str, object]], int]
    produced by this call.

  Examples:
    >>> _get_json(None, "x", "x")  # doctest: +SKIP
  """
  result = client.get_json(path)
  url = base_url.rstrip("/") + "/" + path.lstrip("/")
  if result.status_code == 0:
    print(f"Failed to contact API at {url}: {result.error}")
    return None, 0
  if result.status_code == 404:
    return None, result.status_code
  if result.status_code in (401, 403):
    print(
      f"Authentication with the HPCPerfStats API failed ({result.status_code})."
    )
    print(
      "Obtain an API key from the Machine API keys page on your HPCPerfStats site, "
      "then run this command again with --api-key or --api-key-stdin.\n"
      "The key will be cached in ~/.hpcperfstats-api."
    )
    return None, result.status_code
  if not result.ok:
    print(
      f"API request failed ({result.status_code}) for {url}: {result.error}"
    )
    return None, result.status_code
  if not isinstance(result.data, dict):
    print(f"API returned invalid JSON for {url}")
    return None, result.status_code
  return result.data, result.status_code


def print_jobstats(
  jid: str,
  api_url: str,
  verify_tls: bool,
  api_key: str | None,
  cache_key: bool = True,
) -> int:
  """
  Fetch job + metrics via REST API and print a jobstats-style summary.

  Args:
    jid (str): String for jid.
    api_url (str): String for api url.
    verify_tls (bool): Boolean flag for verify tls.
    api_key (Optional[str]): Api key, or None when absent.
    cache_key (bool): Save ``api_key`` to the key cache once the API
      accepts it; False for a key read from stdin.

  Returns:
    int: 0 on success, 1 when the job could not be fetched (connection,
    authentication, unknown job or any other API error).

  Examples:
    >>> print_jobstats("x", "x", True, None)  # doctest: +SKIP
  """
  client = ApiClient(
    base_url=api_url,
    api_key=api_key,
    verify_tls=verify_tls,
    timeout=30,
  )

  detail, status = _get_json(client, api_url, f"jobs/{jid}/")
  if detail is None:
    # _get_json already printed every failure but the unknown job.
    if status == 404:
      print(f"No job found with id {jid}")
    return 1

  # Authentication succeeded; persist the URL->key mapping.
  if api_key and cache_key:
    save_cached_api_key(api_url, api_key)

  home, _ = _get_json(client, api_url, "home/")
  if home is None:
    home = {}
  hostname = home.get("machine_name", "-")

  job = detail.get("job_data") or {}
  metrics_list = detail.get("metrics_list") or []

  runtime = job.get("runtime") or 0.0
  timelimit = job.get("timelimit")
  runtime_str = _format_timedelta(runtime)
  timelimit_str = _format_timedelta(timelimit)

  queue_wait_hours: float | None = None
  start_time = job.get("start_time")
  submit_time = job.get("submit_time")
  if start_time and submit_time:
    try:
      st = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
      sub = datetime.fromisoformat(str(submit_time).replace("Z", "+00:00"))
      delta = st - sub
      queue_wait_hours = delta.total_seconds() / 3600.0
    except ValueError, TypeError:
      queue_wait_hours = None

  m = _compute_metrics(job, metrics_list)

  width = 79
  print("=" * width)
  print("Slurm Job Statistics".center(width))
  print("=" * width)
  print(f"{'Job ID:':>14} {job.get('jid')}")
  print(
    f"{'User/Account:':>14} {job.get('username')}/{job.get('account') or '-'}"
  )
  print(f"{'Job Name:':>14} {job.get('jobname') or '-'}")
  print(f"{'State:':>14} {job.get('state') or '-'}")
  print(f"{'Nodes:':>14} {job.get('nhosts') or '-'}")
  print(f"{'CPU Cores:':>14} {job.get('ncores') or '-'}")
  print(f"{'QOS/Partition:':>14} {job.get('QOS') or job.get('queue') or '-'}")
  print(f"{'Cluster:':>14} {hostname}")
  print(f"{'Start Time:':>14} {job.get('start_time')}")
  print(f"{'Run Time:':>14} {runtime_str}")
  print(f"{'Time Limit:':>14} {timelimit_str}")
  if queue_wait_hours is not None:
    print(f"{'Queue Wait:':>14} {queue_wait_hours:0.2f} hours")

  print()
  print("Overall Utilization".center(width))
  print("=" * width)
  print(f"  CPU utilization   {_bar(m['cpu_util_pct'])}")
  print(f"  GPU utilization   {_bar(m['gpu_util_pct'])}")
  if m["mem_hwm_gib"] is not None:
    print(f"  Memory HWM        {m['mem_hwm_gib']:.2f} GiB")

  other = [
    v
    for k, v in sorted(m["metrics_by_name"].items())
    if k not in _SHOWN_ABOVE_METRICS
  ]
  if other:
    print()
    print("Selected Metrics".center(width))
    print("=" * width)
    for metric in other:
      value = metric.get("value")
      units = metric.get("units") or ""
      if value is not None:
        display = f"{value!r} {units}".strip()
      else:
        display = metric.get("no_data_reason") or "No data"
      print(f"  {metric.get('metric', ''):20s} {display}")

  return 0


def main(argv: list[str] | None = None) -> int:
  """
  Run this module's command-line entrypoint.

  Args:
    argv (Optional[list[str]]): Argv, or None when absent.

  Returns:
    int: int produced by this call.

  Examples:
    >>> main(None)  # doctest: +SKIP
  """
  parser = argparse.ArgumentParser(
    description="Print an efficiency summary for a single Slurm job.",
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog="""
Environment variables:
  HPCPERFSTATS_TOOLS_INI  Path to INI file with [API] base_url. If set, the
                         default for --api-url is read from this file.
  HPCPERF_API_KEY_URL     Override the URL shown when authentication fails
                         (where to obtain an API key).

Files:
  ~/.hpcperfstats-api  Cached API keys per API base URL. Written after the API accepts --api-key.
                       A key read with --api-key-stdin is never cached.

Exit status:
  0 on success; 1 when the job cannot be fetched (no key, connection,
  authentication, unknown job or any other API error); 2 on a usage error.
""",
  )
  parser.add_argument(
    "--api-url",
    default=get_api_base_url(),
    help="Base URL for the HPCPerfStats REST API (default: from INI or %(default)s)",
  )
  key_source = parser.add_mutually_exclusive_group()
  key_source.add_argument(
    "--api-key",
    help=(
      "API key for authenticating to the HPCPerfStats REST API. "
      "If omitted, a cached key in ~/.hpcperfstats-api is used when present."
    ),
  )
  key_source.add_argument(
    "--api-key-stdin",
    action="store_true",
    help=(
      "Read the API key from the first line of stdin (kept out of argv and "
      "never cached)."
    ),
  )
  parser.add_argument(
    "--insecure",
    action="store_true",
    help="Disable TLS certificate verification for HTTPS requests.",
  )
  parser.add_argument("jid", help="Job id to summarize")
  args = parser.parse_args(argv)
  verify_tls = not args.insecure
  try:
    api_key, source = resolve_api_key(
      args.api_url, args.api_key, args.api_key_stdin
    )
  except ValueError as exc:
    parser.error(str(exc))
  if not api_key:
    help_url = api_key_help_url(args.api_url)
    print(
      f"No API key found. Create one at this browsable page:\n  {help_url}\n"
      "Then run this command again with --api-key (it will be cached for future use).",
      file=sys.stderr,
    )
    return 1
  return print_jobstats(
    args.jid, args.api_url, verify_tls, api_key, cache_key=source != "stdin"
  )


if __name__ == "__main__":
  raise SystemExit(main())

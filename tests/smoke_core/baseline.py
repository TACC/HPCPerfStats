"""Deploy smoke tier state: dir modes, deploy id, summary, restarts.

Layout (created by the daemon's tier wrapper):
``test_runs/deploy_smoke/<deploy_id>/<part>_<tier>/`` holding
``pipeline.log``, ``facts.json`` and ``log_capture_end`` (unix seconds the
log capture ran to). The analyzer adds ``summary.json`` (the baseline the
next tier diffs against), ``report.json`` and ``report.md``. The deploy and
tier dirs must be 0700 and every file 0600: files the wrapper wrote with a
looser umask are tightened here, a loose directory is also reported.

A tier whose daemon restarted since the previous tier (StartedAt changed,
the main process start time moved, census ``uptime_s`` fell, or a
``boot_ready`` line appears in a T1/T2 window) is rebaselined: diffs of
in-memory counters start from the first census line of its own window.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  DEPLOY_ID_RE (re.Pattern[str]): ``<UTC StartedAt YYYYMMDDTHHMMSSZ>-<image
    id 12 hex>``.
  DIR_MODE (int): Required mode of the deploy and tier dirs.
  FILE_MODE (int): Required mode of every tier file.
  SUMMARY_NAME (str): Summary file name.
  CAPTURE_END_NAME (str): Log capture end file name (wrapper-written).
  LOG_NAME (str): Captured pipeline log file name.
  FACTS_NAME (str): Facts document file name.
  SUMMARY_SCHEMA_VERSION (int): ``summary.json`` ``schema_version``.
  _TIER_FILES (tuple[str, ...]): Files whose modes are checked.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from site_smoke.finding import Finding

if TYPE_CHECKING:
  from smoke_core.profile import DaemonProfile

DEPLOY_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$")
DIR_MODE = 0o700
FILE_MODE = 0o600
SUMMARY_NAME = "summary.json"
CAPTURE_END_NAME = "log_capture_end"
LOG_NAME = "pipeline.log"
FACTS_NAME = "facts.json"
SUMMARY_SCHEMA_VERSION = 1
_TIER_FILES = (LOG_NAME, FACTS_NAME, CAPTURE_END_NAME)


@dataclass
class Previous:
  """What the analyzer read from the previous tier's dir.

  Attributes:
    dir (Path | None): The previous tier dir, or None at T0.
    summary (dict | None): Its ``summary.json``.
    facts (dict | None): Its ``facts.json``.
    capture_end (float | None): Its ``log_capture_end``.
    problems (list[str]): Why a present dir gave no summary or facts.
  """

  dir: Path | None = None
  summary: dict | None = None
  facts: dict | None = None
  capture_end: float | None = None
  problems: list[str] = field(default_factory=list)


def harness_finding(
  fid: str, severity: str, message: str, **extra: Any
) -> Finding:
  """Build a harness-layer finding (a ``fail`` makes the run exit 3).

  Args:
    fid (str): ``<PREFIX>-HARNESS-...`` or ``<PREFIX>-BASELINE-...`` id.
    severity (str): ``fail``, ``warn``, ``info`` or ``n/a``.
    message (str): Human summary.
    **extra (Any): Other ``Finding`` fields (``expected``, ``actual``).

  Returns:
    Finding: Validated finding.

  Examples:
    >>> harness_finding("SYNC-HARNESS-X", "fail", "boom").layer
    'harness'
  """
  f = Finding(fid, severity, "harness", "real-data", message=message, **extra)
  f.validate()
  return f


def check_deploy_id(
  deploy_id: str, tier_dir: Path, profile: DaemonProfile
) -> list[Finding]:
  """Validate the deploy id shape and that it names the deploy dir.

  Args:
    deploy_id (str): ``--deploy-id`` value.
    tier_dir (Path): ``<deploy dir>/<part>_<tier>``.
    profile (DaemonProfile): Daemon (finding id prefix).

  Returns:
    list[Finding]: ``<PREFIX>-HARNESS-DEPLOY-ID`` fail on a bad shape, warn
    when the deploy dir has another name; empty when both hold.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> check_deploy_id(
    ...   "20261130T062431Z-90722294517c",
    ...   Path("/x/20261130T062431Z-90722294517c/sync_t0"),
    ...   NS(harness_id=lambda s: f"SYNC-HARNESS-{s}"),
    ... )
    []
  """
  fid = profile.harness_id("DEPLOY-ID")
  if not DEPLOY_ID_RE.match(deploy_id):
    return [
      harness_finding(
        fid,
        "fail",
        f"deploy id {deploy_id!r} is not <YYYYMMDDTHHMMSSZ>-<12 hex>",
        expected=DEPLOY_ID_RE.pattern,
        actual=deploy_id,
      )
    ]
  if tier_dir.parent.name != deploy_id:
    return [
      harness_finding(
        fid,
        "warn",
        f"deploy dir {tier_dir.parent.name} is not named after {deploy_id}",
        expected=deploy_id,
        actual=tier_dir.parent.name,
      )
    ]
  return []


def check_modes(tier_dir: Path, profile: DaemonProfile) -> list[Finding]:
  """Require 0700 deploy/tier dirs and 0600 tier files, tightening them.

  A file the wrapper wrote with a looser umask sits inside a 0700 dir, so
  it is tightened and named in an info finding; a loose dir exposed the
  data and is a warn after tightening; a mode that cannot be fixed fails.

  Args:
    tier_dir (Path): ``<deploy dir>/<part>_<tier>``.
    profile (DaemonProfile): Daemon (finding id prefix).

  Returns:
    list[Finding]: One ``<PREFIX>-BASELINE-MODE`` finding.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> check_modes(Path("/nonexistent/x/sync_t0"), NS(id_prefix="SYNC"))[
    ...   0
    ... ].severity
    'fail'
  """
  loose_dirs: list[str] = []
  loose_files: list[str] = []
  errors: list[str] = []
  targets = [(tier_dir.parent, DIR_MODE), (tier_dir, DIR_MODE)]
  targets += [(tier_dir / name, FILE_MODE) for name in _TIER_FILES]
  for path, mode in targets:
    try:
      st = os.lstat(path)
    except FileNotFoundError:
      if mode == DIR_MODE:
        errors.append(f"{path} missing")
      continue
    except OSError as exc:
      errors.append(f"{path}: {exc}")
      continue
    if stat.S_ISLNK(st.st_mode):
      errors.append(f"{path} is a symlink")
      continue
    if stat.S_IMODE(st.st_mode) & 0o077 == 0:
      continue
    (loose_dirs if mode == DIR_MODE else loose_files).append(
      f"{path.name}={oct(stat.S_IMODE(st.st_mode))}"
    )
    try:
      os.chmod(path, mode)
    except OSError as exc:
      errors.append(f"chmod {path}: {exc}")
  fid = f"{profile.id_prefix}-BASELINE-MODE"
  if errors:
    return [harness_finding(fid, "fail", "; ".join(errors))]
  if loose_dirs:
    return [
      harness_finding(
        fid,
        "warn",
        "deploy/tier dir was group or world accessible, now 0700: "
        + ", ".join(loose_dirs + loose_files),
      )
    ]
  if loose_files:
    return [
      harness_finding(
        fid, "info", "tightened to 0600: " + ", ".join(loose_files)
      )
    ]
  return [harness_finding(fid, "info", "deploy and tier dirs 0700, files 0600")]


def write_private(path: Path, text: str) -> None:
  """Write ``text`` to ``path`` atomically with mode 0600.

  Args:
    path (Path): File to create or replace.
    text (str): Content.

  Returns:
    None

  Examples:
    >>> write_private(Path("/tmp/x.json"), "{}")  # doctest: +SKIP
  """
  tmp = path.with_name(f".{path.name}.tmp")
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
  with os.fdopen(fd, "w", encoding="utf-8") as handle:
    handle.write(text)
  os.chmod(tmp, FILE_MODE)
  os.replace(tmp, path)


def read_capture_end(tier_dir: Path) -> float | None:
  """Read the wrapper's ``log_capture_end`` (unix seconds).

  Args:
    tier_dir (Path): Tier dir.

  Returns:
    float | None: Seconds, or None when absent or unreadable.

  Examples:
    >>> read_capture_end(Path("/nonexistent")) is None
    True
  """
  try:
    return float((tier_dir / CAPTURE_END_NAME).read_text().split()[0])
  except OSError, ValueError, IndexError:
    return None


def read_json(path: Path) -> tuple[dict | None, str | None]:
  """Load a JSON object file.

  Args:
    path (Path): File.

  Returns:
    tuple[dict | None, str | None]: ``(doc, None)`` or ``(None, reason)``.

  Examples:
    >>> read_json(Path("/nonexistent.json"))[1]
    'missing'
  """
  try:
    doc = json.loads(path.read_text(encoding="utf-8"))
  except FileNotFoundError:
    return None, "missing"
  except (OSError, ValueError) as exc:
    return None, f"unreadable: {type(exc).__name__}: {exc}"
  if not isinstance(doc, dict):
    return None, "not a JSON object"
  return doc, None


def load_previous(prev_dir: Path | None) -> Previous:
  """Read the previous tier's summary, facts and capture end.

  Args:
    prev_dir (Path | None): ``--prev-tier-dir``, or None.

  Returns:
    Previous: What could be read, with the reasons for what could not.

  Examples:
    >>> load_previous(None).summary is None
    True
  """
  if prev_dir is None:
    return Previous()
  prev = Previous(dir=prev_dir, capture_end=read_capture_end(prev_dir))
  prev.summary, why = read_json(prev_dir / SUMMARY_NAME)
  if why:
    prev.problems.append(f"{prev_dir.name}/{SUMMARY_NAME} {why}")
  elif prev.summary.get("schema_version") != SUMMARY_SCHEMA_VERSION:
    prev.problems.append(f"{prev_dir.name}/{SUMMARY_NAME} schema mismatch")
    prev.summary = None
  prev.facts, why = read_json(prev_dir / FACTS_NAME)
  if why:
    prev.problems.append(f"{prev_dir.name}/{FACTS_NAME} {why}")
  if prev.capture_end is None and prev.summary:
    prev.capture_end = prev.summary.get("capture_end")
  return prev


def main_start_unix(facts: dict | None, profile: DaemonProfile) -> float | None:
  """Return the start time of the daemon's single main in the facts.

  Args:
    facts (dict | None): Facts document; its ``processes[<name>]`` rows
      carry ``role``, ``jid_run`` and ``start_unix``.
    profile (DaemonProfile): Daemon (``name`` keys the process rows).

  Returns:
    float | None: ``start_unix`` of the non-``--jid`` main (role ``main``
    or ``untitled``), or None when the census is missing or does not show
    exactly one.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> main_start_unix(
    ...   {
    ...     "processes": {
    ...       "sync_timedb": [
    ...         {"role": "main", "jid_run": False, "start_unix": 5.0}
    ...       ]
    ...     }
    ...   },
    ...   NS(name="sync_timedb"),
    ... )
    5.0
  """
  procs = (facts or {}).get("processes")
  if not isinstance(procs, dict) or "skipped" in procs:
    return None
  starts = [
    p.get("start_unix")
    for p in procs.get(profile.name) or []
    if p.get("role") in ("main", "untitled") and not p.get("jid_run")
  ]
  return starts[0] if len(starts) == 1 else None


def detect_restart(
  *,
  tier: str,
  prev_summary: dict | None,
  started_at: float,
  main_start: float | None,
  uptimes: list[float],
  boot_ready_seen: bool,
  slack_s: float,
  daemon: str,
) -> str | None:
  """Say why the daemon restarted since the previous tier, if it did.

  Args:
    tier (str): ``t0``, ``t1`` or ``t2`` (T0 never rebaselines).
    prev_summary (dict | None): Previous tier ``summary.json``.
    started_at (float): Container StartedAt (unix) of this tier.
    main_start (float | None): ``main_start_unix`` of this tier's facts.
    uptimes (list[float]): Census ``uptime_s`` of this window's census
      lines, in order.
    boot_ready_seen (bool): A ``boot_ready`` line is in this window.
    slack_s (float): Allowed drift of the main start time.
    daemon (str): Daemon name in the main-start reason.

  Returns:
    str | None: The first reason found, or None.

  Examples:
    >>> detect_restart(
    ...   tier="t1",
    ...   prev_summary={"started_at": 1.0},
    ...   started_at=2.0,
    ...   main_start=None,
    ...   uptimes=[],
    ...   boot_ready_seen=False,
    ...   slack_s=2.0,
    ...   daemon="listend",
    ... )
    'pipeline StartedAt changed 1 -> 2'
  """
  if tier == "t0" or prev_summary is None:
    return None
  prev_started = prev_summary.get("started_at")
  if prev_started is not None and int(prev_started) != int(started_at):
    return f"pipeline StartedAt changed {prev_started:g} -> {started_at:g}"
  prev_main = prev_summary.get("main_start_unix")
  if (
    prev_main is not None
    and main_start is not None
    and abs(prev_main - main_start) > slack_s
  ):
    return f"{daemon} main start moved {prev_main:g} -> {main_start:g}"
  last_up = (prev_summary.get("last_census") or {}).get("tokens", {})
  prev_up = _float(last_up.get("uptime_s"))
  chain = ([prev_up] if prev_up is not None else []) + uptimes
  for before, after in itertools.pairwise(chain):
    if after < before:
      return f"census uptime_s fell {before:g} -> {after:g}"
  if boot_ready_seen:
    return "boot_ready logged in this tier's window"
  return None


def _float(value: Any) -> float | None:
  """Parse a token value as float; None for ``-``, empty or junk.

  Args:
    value (Any): Token value.

  Returns:
    float | None: Parsed value.

  Examples:
    >>> (_float("4.5"), _float("-"))
    (4.5, None)
  """
  try:
    return float(value)
  except TypeError, ValueError:
    return None


def build_summary(
  *,
  tier: str,
  deploy_id: str,
  started_at: float,
  capture_end: float,
  main_start: float | None,
  restarted: str | None,
  log_first: float | None,
  log_last: float | None,
  **snapshot: Any,
) -> dict:
  """Build the ``summary.json`` baseline of one tier.

  Args:
    tier (str): Tier name.
    deploy_id (str): Deploy id.
    started_at (float): Container StartedAt (unix).
    capture_end (float): Log capture end (unix).
    main_start (float | None): Main process start (unix).
    restarted (str | None): Restart reason when this tier rebaselined.
    log_first (float | None): First log timestamp (unix).
    log_last (float | None): Last log timestamp (unix).
    **snapshot (Any): The daemon's baseline fields, stored as given. The
      driver passes ``first_census``, ``last_census``, ``last_status``
      (``{"ts", "tokens"}`` or None) and ``boot`` (``boot_ready`` tokens
      or None); ``last_census.tokens.uptime_s`` feeds the next tier's
      restart detection. Daemons add their own (sync: ``group_e``,
      ``counts``).

  Returns:
    dict: JSON-ready summary.

  Examples:
    >>> build_summary(
    ...   tier="t0",
    ...   deploy_id="d",
    ...   started_at=1.0,
    ...   capture_end=2.0,
    ...   main_start=None,
    ...   restarted=None,
    ...   log_first=None,
    ...   log_last=None,
    ...   counts={},
    ... )["counts"]
    {}
  """
  return {
    "schema_version": SUMMARY_SCHEMA_VERSION,
    "tier": tier,
    "deploy_id": deploy_id,
    "started_at": started_at,
    "capture_end": capture_end,
    "main_start_unix": main_start,
    "log_first": log_first,
    "log_last": log_last,
    **snapshot,
    "rebaselined": restarted is not None,
    "restarted": restarted,
  }


def write_summary(tier_dir: Path, summary: dict) -> Path:
  """Write ``summary.json`` (0600, atomic).

  Args:
    tier_dir (Path): Tier dir.
    summary (dict): ``build_summary`` result.

  Returns:
    Path: The written file.

  Examples:
    >>> write_summary(Path("/tmp"), {})  # doctest: +SKIP
    PosixPath('/tmp/summary.json')
  """
  path = tier_dir / SUMMARY_NAME
  write_private(path, json.dumps(summary, indent=2, sort_keys=True) + "\n")
  return path

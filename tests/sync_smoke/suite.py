"""Deploy smoke suite state: ``suite.json`` / ``suite.md`` per deploy dir.

``tests/run_deploy_smoke.sh`` runs ``python3 -m sync_smoke suite <command>``
in a one-shot container on the pipeline image (no host Python on deploy
hosts), with ``test_runs/deploy_smoke`` bind-mounted read-write. Every
command takes ``<deploy dir>/suite.lock`` (``fcntl.flock``), loads the
state, changes it, writes ``suite.json`` atomically (tmp + ``os.replace``)
and re-renders ``suite.md``, so the T0 run, the T1/T2 timer units and
``--status`` can update one file in any order. The last stdout line is
``suite: exit=<n>`` (the overall exit: the highest tier exit, at least 1
while a tier is overdue). Stdlib only: the pipeline image has no extra
packages.

A ``SUPERSEDED`` marker file in the deploy dir (written by the bash wrapper,
which needs no container for it) turns every tier that is still
``scheduled``, ``running`` or ``overdue`` into ``superseded`` the next time
the state is loaded; ``begin`` removes it, since the wrapper calls ``begin``
only for the deploy that is running now.

Each tier holds its smoke parts (``site``, ``sync``, ``listend``,
``metrics`` or any later part) in a ``parts`` dict keyed by part name,
recorded with ``record --part NAME=EXIT[,DIR]`` or
``--part NAME=skip:REASON``, so a new part needs no change here. A schema 1
document (``site`` / ``sync`` keys per tier, written by an older checkout)
loads as schema 2 and is saved as schema 2. Rolling the harness back to a
checkout that only reads schema 1 needs the schema 2 deploy dirs pruned (or
left to expire): that checkout rejects them.

Attributes:
  SCHEMA_VERSION (int): ``suite.json`` ``schema_version``.
  LEGACY_SCHEMA_VERSION (int): Older ``schema_version`` that ``load``
    upgrades.
  LEGACY_PARTS (tuple[str, ...]): Per-tier part keys of a legacy document.
  PART_NAME_RE (re.Pattern[str]): Part name (``site``, ``listend``...).
  SOURCE_DIR_RE (re.Pattern[str]): Checkout-relative ``source_dir`` of a
    part (its run dir outside the deploy dir).
  TIERS (tuple[str, ...]): Tier keys in run order.
  TIER_STATUSES (tuple[str, ...]): Allowed tier ``status`` values.
  OPEN_STATUSES (frozenset[str]): Statuses a superseded deploy ends.
  DEPLOY_KIND_TIERS (dict[str, tuple[str, ...]]): Tiers each
    ``--deploy-kind`` runs; the others are ``skipped``.
  TIER_OFFSET_S (dict[str, int]): Due time of each tier after the pipeline
    ``StartedAt``.
  OVERDUE_GRACE_S (int): A scheduled tier this long past ``due_at`` is
    ``overdue`` (``SUITE-TIER-OVERDUE``).
  KEEP_DEPLOY_DIRS (int): Newest deploy dirs ``prune`` keeps by default.
  DEPLOY_ID_RE (re.Pattern[str]): ``<UTC StartedAt>-<image id 12>``.
  REPORTS_ROOT (str): Checkout-relative deploy smoke root (for paths in
    ``suite.md``).
  SUITE_JSON (str): State file name.
  SUITE_MD (str): Rendered summary file name.
  LOCK_NAME (str): Lock file name.
  SUPERSEDED_MARKER (str): Marker file name (see module docstring).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2
LEGACY_SCHEMA_VERSION = 1
LEGACY_PARTS = ("site", "sync")
PART_NAME_RE = re.compile(r"[a-z][a-z0-9]{0,31}")
SOURCE_DIR_RE = re.compile(r"test_runs(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+")
TIERS = ("t0", "t1", "t2")
TIER_STATUSES = (
  "scheduled",
  "running",
  "done",
  "superseded",
  "skipped",
  "overdue",
)
OPEN_STATUSES = frozenset({"scheduled", "running", "overdue"})
DEPLOY_KIND_TIERS = {
  "full": ("t0", "t1", "t2"),
  "interpreter": ("t0",),
  "pool": ("t0", "t1"),
}
TIER_OFFSET_S = {"t0": 15 * 60, "t1": 4 * 3600, "t2": 24 * 3600}
OVERDUE_GRACE_S = 3600
KEEP_DEPLOY_DIRS = 20
DEPLOY_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$")
REPORTS_ROOT = "test_runs/deploy_smoke"
SUITE_JSON = "suite.json"
SUITE_MD = "suite.md"
LOCK_NAME = "suite.lock"
SUPERSEDED_MARKER = "SUPERSEDED"


def iso_z(ts: float) -> str:
  """Format a unix time as a second-resolution UTC ISO string.

  Args:
    ts (float): Unix seconds.

  Returns:
    str: ``YYYY-MM-DDTHH:MM:SSZ``.

  Examples:
    >>> iso_z(0)
    '1970-01-01T00:00:00Z'
  """
  return datetime.fromtimestamp(int(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> float:
  """Parse an ``iso_z`` string back to unix seconds.

  Args:
    text (str): ``YYYY-MM-DDTHH:MM:SSZ``.

  Returns:
    float: Unix seconds.

  Examples:
    >>> parse_iso("1970-01-01T01:00:00Z")
    3600.0
  """
  return datetime.fromisoformat(text).timestamp()


def empty_tier(status: str, due_at: str | None) -> dict[str, Any]:
  """Build a tier entry with nothing run yet.

  Args:
    status (str): Initial status (``scheduled`` or ``skipped``).
    due_at (str | None): ISO due time.

  Returns:
    dict[str, Any]: Tier entry in the ``suite_schema.json`` shape.

  Examples:
    >>> empty_tier("skipped", None)["parts"]
    {}
  """
  return {
    "status": status,
    "due_at": due_at,
    "started_at": None,
    "finished_at": None,
    "unit": None,
    "parts": {},
    "exit": None,
  }


def part_entry(
  exit_code: int | None,
  report_dir: str | None = None,
  skipped_reason: str | None = None,
  source_dir: str | None = None,
) -> dict[str, Any]:
  """Build one part entry of a tier's ``parts`` dict.

  Args:
    exit_code (int | None): Part exit (0-3); None when skipped.
    report_dir (str | None): Part dir relative to the deploy dir.
    skipped_reason (str | None): Why the part did not run.
    source_dir (str | None): Checkout-relative run dir the report was
      copied from (the site part).

  Returns:
    dict[str, Any]: Part entry in the ``suite_schema.json`` shape.

  Examples:
    >>> part_entry(0, "sync_t0")["report_dir"]
    'sync_t0'
  """
  return {
    "exit": exit_code,
    "report_dir": report_dir,
    "skipped_reason": skipped_reason,
    "source_dir": source_dir,
  }


def new_suite(
  deploy_id: str,
  pipeline_image: str,
  started_at: float,
  deploy_kind: str,
  now: float,
  checkout_commit: str | None = None,
) -> dict[str, Any]:
  """Build the initial state of a deploy.

  Tiers the deploy kind runs start ``scheduled`` at ``StartedAt`` plus
  their ``TIER_OFFSET_S``; the others are ``skipped``.

  Args:
    deploy_id (str): Deploy id (``DEPLOY_ID_RE``).
    pipeline_image (str): Full pipeline image ID.
    started_at (float): Pipeline container ``StartedAt`` (unix).
    deploy_kind (str): Key of ``DEPLOY_KIND_TIERS``.
    now (float): Creation time (unix).
    checkout_commit (str | None): Harness checkout commit, when known.

  Returns:
    dict[str, Any]: New ``suite.json`` document.

  Examples:
    >>> s = new_suite("20261130T120000Z-" + "a" * 12, "a" * 64, 0, "pool", 0)
    >>> [s[t]["status"] for t in TIERS]
    ['scheduled', 'scheduled', 'skipped']
  """
  suite: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "deploy_id": deploy_id,
    "pipeline_image": pipeline_image,
    "started_at": iso_z(started_at),
    "deploy_kind": deploy_kind,
    "created_at": iso_z(now),
    "checkout_commit": checkout_commit,
  }
  for tier in TIERS:
    if tier in DEPLOY_KIND_TIERS[deploy_kind]:
      suite[tier] = empty_tier(
        "scheduled", iso_z(started_at + TIER_OFFSET_S[tier])
      )
    else:
      suite[tier] = empty_tier("skipped", None)
  suite["exit"] = 0
  suite["notes"] = []
  return suite


def mark_superseded(suite: dict[str, Any], reason: str) -> bool:
  """Turn every open tier into ``superseded``.

  Args:
    suite (dict[str, Any]): State to change in place.
    reason (str): Note recorded once per call that changed a tier.

  Returns:
    bool: True when at least one tier changed.

  Examples:
    >>> s = new_suite("20261130T120000Z-" + "a" * 12, "a" * 64, 0, "full", 0)
    >>> mark_superseded(s, "newer deploy"), s["t1"]["status"]
    (True, 'superseded')
  """
  changed = False
  for tier in TIERS:
    if suite[tier]["status"] in OPEN_STATUSES:
      suite[tier]["status"] = "superseded"
      changed = True
  if changed:
    suite["notes"].append(f"superseded: {reason}")
  return changed


def refresh(suite: dict[str, Any], now: float) -> None:
  """Mark overdue tiers and recompute the overall exit.

  A ``scheduled`` tier more than ``OVERDUE_GRACE_S`` past ``due_at`` (its
  timer was lost, e.g. to a reboot) becomes ``overdue``. The overall exit
  is the highest tier exit, and at least 1 while a tier is overdue.

  Args:
    suite (dict[str, Any]): State to change in place.
    now (float): Current unix time.

  Returns:
    None

  Examples:
    >>> s = new_suite("20261130T120000Z-" + "a" * 12, "a" * 64, 0, "full", 0)
    >>> refresh(s, 30 * 3600)
    >>> s["t2"]["status"], s["exit"]
    ('overdue', 1)
  """
  exit_code = 0
  for tier in TIERS:
    entry = suite[tier]
    if (
      entry["status"] == "scheduled"
      and entry["due_at"] is not None
      and now > parse_iso(entry["due_at"]) + OVERDUE_GRACE_S
    ):
      entry["status"] = "overdue"
    if entry["status"] == "overdue":
      exit_code = max(exit_code, 1)
    if entry["exit"] is not None:
      exit_code = max(exit_code, entry["exit"])
  suite["exit"] = exit_code


def report_path(suite: dict[str, Any], rel_dir: str | None) -> str:
  """Checkout-relative ``report.md`` path of a part, or ``-``.

  Args:
    suite (dict[str, Any]): State (for the deploy id).
    rel_dir (str | None): Part dir relative to the deploy dir.

  Returns:
    str: ``test_runs/deploy_smoke/<id>/<rel_dir>/report.md`` or ``-``.

  Examples:
    >>> report_path({"deploy_id": "D"}, "sync_t0")
    'test_runs/deploy_smoke/D/sync_t0/report.md'
    >>> report_path({"deploy_id": "D"}, None)
    '-'
  """
  if rel_dir is None:
    return "-"
  return f"{REPORTS_ROOT}/{suite['deploy_id']}/{rel_dir}/report.md"


def _part_text(part: dict[str, Any]) -> str:
  """Describe one part of a tier for ``suite.md``.

  Args:
    part (dict[str, Any]): Entry of the tier's ``parts`` dict.

  Returns:
    str: ``exit=<n>``, ``skipped (<reason>)`` or ``-``.

  Examples:
    >>> _part_text({"exit": 2, "report_dir": "sync_t0"})
    'exit=2'
    >>> _part_text({"exit": None, "skipped_reason": "no key"})
    'skipped (no key)'
  """
  if part.get("skipped_reason"):
    return f"skipped ({part['skipped_reason']})"
  if part["exit"] is None:
    return "-"
  return f"exit={part['exit']}"


def render_markdown(suite: dict[str, Any]) -> str:
  """Render ``suite.md``: one line per tier plus its parts' report paths.

  A deploy kind that skips tiers gets a note: checks that run only at a
  skipped tier are reported ``not scheduled`` (info) by each part.

  Args:
    suite (dict[str, Any]): Refreshed state.

  Returns:
    str: Markdown text ending in a newline.

  Examples:
    >>> s = new_suite("20261130T120000Z-" + "a" * 12, "a" * 64, 0, "pool", 0)
    >>> md = render_markdown(s)
    >>> "- t1: scheduled" in md, "pool deploys skip t2" in md
    (True, True)
  """
  kind = suite["deploy_kind"]
  lines = [
    f"# Deploy smoke {suite['deploy_id']}",
    "",
    f"- Pipeline image: {suite['pipeline_image'][:12]}",
    f"- Pipeline started: {suite['started_at']}",
    f"- Deploy kind: {kind}",
    f"- Checkout commit: {suite['checkout_commit'] or '-'}",
    f"- Overall exit: {suite['exit']}",
  ]
  skipped = [t for t in TIERS if t not in DEPLOY_KIND_TIERS[kind]]
  if skipped:
    lines.append(
      f"- Not scheduled: {kind} deploys skip {', '.join(skipped)}; checks"
      " that run only there are reported not scheduled (info)"
    )
  lines += ["", "## Tiers", ""]
  for tier in TIERS:
    entry = suite[tier]
    exit_text = "-" if entry["exit"] is None else entry["exit"]
    parts = "".join(
      f" {name}={_part_text(part)}" for name, part in entry["parts"].items()
    )
    lines.append(
      f"- {tier}: {entry['status']} due={entry['due_at'] or '-'}"
      f" finished={entry['finished_at'] or '-'} exit={exit_text}{parts}"
    )
    if entry["status"] == "overdue":
      lines.append(
        f"  - SUITE-TIER-OVERDUE: {tier} was due {entry['due_at']} and never"
        " ran (timer lost, e.g. to a reboot)"
      )
    for name, part in entry["parts"].items():
      if part["report_dir"] is not None:
        lines.append(f"  - {name}: {report_path(suite, part['report_dir'])}")
  if suite["notes"]:
    lines += ["", "## Notes", ""]
    lines += [f"- {note}" for note in suite["notes"]]
  return "\n".join(lines) + "\n"


def _write_atomic(path: Path, text: str) -> None:
  """Replace ``path`` with ``text`` via a temp file and ``os.replace``.

  Args:
    path (Path): Target file.
    text (str): New content.

  Returns:
    None

  Examples:
    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp())
    >>> _write_atomic(d / "x.txt", "hi\\n")
    >>> (d / "x.txt").read_text()
    'hi\\n'
  """
  tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
  with tmp.open("w", encoding="utf-8") as fh:
    fh.write(text)
    fh.flush()
    os.fsync(fh.fileno())
  os.replace(tmp, path)


@contextlib.contextmanager
def locked(deploy_dir: Path) -> Iterator[None]:
  """Hold the exclusive ``suite.lock`` of a deploy dir.

  Args:
    deploy_dir (Path): Deploy dir (must exist).

  Yields:
    None: While the lock is held.

  Examples:
    >>> import tempfile
    >>> with locked(Path(tempfile.mkdtemp())):
    ...   pass
  """
  with (deploy_dir / LOCK_NAME).open("a") as fh:
    fcntl.flock(fh, fcntl.LOCK_EX)
    try:
      yield
    finally:
      fcntl.flock(fh, fcntl.LOCK_UN)


def upgrade_legacy(suite: dict[str, Any]) -> None:
  """Turn a schema 1 document into schema 2 in place.

  Each tier's ``site`` / ``sync`` entries move into ``parts``; a part
  that never ran (no exit, report dir or skip reason) is dropped.

  Args:
    suite (dict[str, Any]): Schema 1 state.

  Returns:
    None

  Examples:
    >>> s = {"schema_version": 1}
    >>> for t in TIERS:
    ...   s[t] = {
    ...     "site": {"exit": None, "report_dir": None, "skipped_reason": None},
    ...     "sync": {"exit": 0, "report_dir": "x"},
    ...   }
    >>> upgrade_legacy(s)
    >>> list(s["t0"]["parts"]), s["schema_version"]
    (['sync'], 2)
  """
  for tier in TIERS:
    entry = suite[tier]
    entry["parts"] = {}
    for name in LEGACY_PARTS:
      old = entry.pop(name)
      reason = old.get("skipped_reason")
      if old["exit"] is None and old["report_dir"] is None and not reason:
        continue
      entry["parts"][name] = part_entry(old["exit"], old["report_dir"], reason)
  suite["schema_version"] = SCHEMA_VERSION
  suite["checkout_commit"] = None


def load(deploy_dir: Path) -> dict[str, Any] | None:
  """Read ``suite.json`` and apply a ``SUPERSEDED`` marker.

  A schema 1 document is upgraded to schema 2 (``upgrade_legacy``); the
  next ``save`` writes it as schema 2.

  Args:
    deploy_dir (Path): Deploy dir.

  Returns:
    dict[str, Any] | None: State, or None when there is no ``suite.json``.

  Raises:
    ValueError: ``suite.json`` is not a schema version 1 or 2 object.

  Examples:
    >>> import tempfile
    >>> load(Path(tempfile.mkdtemp())) is None
    True
  """
  path = deploy_dir / SUITE_JSON
  if not path.is_file():
    return None
  suite = json.loads(path.read_text(encoding="utf-8"))
  version = suite.get("schema_version") if isinstance(suite, dict) else None
  if version == LEGACY_SCHEMA_VERSION:
    upgrade_legacy(suite)
  elif version != SCHEMA_VERSION:
    raise ValueError(f"{path}: not a schema_version 1 or 2 suite document")
  marker = deploy_dir / SUPERSEDED_MARKER
  if marker.is_file():
    reason = marker.read_text(encoding="utf-8").strip() or "newer deploy"
    mark_superseded(suite, reason)
  return suite


def save(deploy_dir: Path, suite: dict[str, Any], now: float) -> None:
  """Refresh, then write ``suite.json`` and ``suite.md``.

  Args:
    deploy_dir (Path): Deploy dir.
    suite (dict[str, Any]): State to write (refreshed in place).
    now (float): Current unix time.

  Returns:
    None

  Examples:
    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp())
    >>> s = new_suite("20261130T120000Z-" + "a" * 12, "a" * 64, 0, "full", 0)
    >>> save(d, s, 0)
    >>> sorted(p.name for p in d.iterdir())
    ['suite.json', 'suite.md']
  """
  refresh(suite, now)
  _write_atomic(deploy_dir / SUITE_JSON, json.dumps(suite, indent=2) + "\n")
  _write_atomic(deploy_dir / SUITE_MD, render_markdown(suite))


def _require(suite: dict[str, Any] | None, deploy_dir: Path) -> dict[str, Any]:
  """Return the loaded state or fail when the deploy has none yet.

  Args:
    suite (dict[str, Any] | None): Result of ``load``.
    deploy_dir (Path): Deploy dir (for the message).

  Returns:
    dict[str, Any]: The state.

  Raises:
    ValueError: No ``suite.json`` (``begin`` was never run).

  Examples:
    >>> _require({"deploy_id": "D"}, Path("."))["deploy_id"]
    'D'
  """
  if suite is None:
    raise ValueError(f"{deploy_dir}: no {SUITE_JSON}; run begin first")
  return suite


def cmd_begin(args: argparse.Namespace, now: float) -> dict[str, Any]:
  """Create the state if needed and mark a tier ``running``.

  Removes a stale ``SUPERSEDED`` marker first: the wrapper calls ``begin``
  only for the deploy whose pipeline is running now. A given
  ``--checkout-commit`` replaces the recorded one (the harness that ran the
  latest tier).

  Args:
    args (argparse.Namespace): ``begin`` options.
    now (float): Current unix time.

  Returns:
    dict[str, Any]: Saved state.

  Raises:
    ValueError: The stored deploy id differs from ``--deploy-id``.

  Examples:
    >>> import tempfile
    >>> ns = argparse.Namespace(
    ...   deploy_dir=Path(tempfile.mkdtemp()),
    ...   tier="t0",
    ...   deploy_id="20261130T120000Z-" + "a" * 12,
    ...   pipeline_image="a" * 64,
    ...   started_at=0,
    ...   deploy_kind="full",
    ...   unit=None,
    ...   note=[],
    ...   checkout_commit="c0ffee1",
    ... )
    >>> cmd_begin(ns, 1000)["t0"]["status"]
    'running'
  """
  deploy_dir: Path = args.deploy_dir
  (deploy_dir / SUPERSEDED_MARKER).unlink(missing_ok=True)
  suite = load(deploy_dir)
  if suite is None:
    suite = new_suite(
      args.deploy_id,
      args.pipeline_image,
      args.started_at,
      args.deploy_kind,
      now,
    )
  elif suite["deploy_id"] != args.deploy_id:
    raise ValueError(
      f"{deploy_dir}: holds deploy {suite['deploy_id']}, not {args.deploy_id}"
    )
  if args.checkout_commit:
    suite["checkout_commit"] = args.checkout_commit
  suite[args.tier].update(
    status="running",
    started_at=iso_z(now),
    finished_at=None,
    unit=args.unit,
    parts={},
    exit=None,
  )
  suite["notes"] += [f"{args.tier}: {note}" for note in args.note]
  save(deploy_dir, suite, now)
  return suite


def cmd_record(args: argparse.Namespace, now: float) -> dict[str, Any]:
  """Record a finished tier's part results.

  Every part counts alike: its exit, 1 for a skipped part (like a
  ``skipped`` finding), and 3 when its report dir holds no ``report.json``
  (the run or the copy failed). The tier exit is the worst part's; a tier
  with no part recorded is a harness error (3).

  Args:
    args (argparse.Namespace): ``record`` options (``part``: list of
      ``(name, exit, report_dir, skipped_reason)``; ``source_dir``: list of
      ``(name, path)``).
    now (float): Current unix time.

  Returns:
    dict[str, Any]: Saved state.

  Raises:
    ValueError: A part is given twice, a report dir belongs to another part
      or tier, or a source dir names no recorded part.

  Examples:
    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp())
    >>> ns = argparse.Namespace(
    ...   deploy_dir=d,
    ...   tier="t0",
    ...   deploy_id="20261130T120000Z-" + "a" * 12,
    ...   pipeline_image="a" * 64,
    ...   started_at=0,
    ...   deploy_kind="full",
    ...   unit=None,
    ...   note=[],
    ...   checkout_commit=None,
    ... )
    >>> _ = cmd_begin(ns, 1000)
    >>> (d / "sync_t0").mkdir()
    >>> (d / "sync_t0" / "report.json").write_text("{}")
    2
    >>> rec = argparse.Namespace(
    ...   deploy_dir=d,
    ...   tier="t0",
    ...   part=[("site", None, None, "no key"), ("sync", 0, "sync_t0", None)],
    ...   source_dir=[],
    ... )
    >>> cmd_record(rec, 2000)["t0"]["exit"]
    1
  """
  deploy_dir: Path = args.deploy_dir
  suite = _require(load(deploy_dir), deploy_dir)
  entry = suite[args.tier]
  parts: dict[str, dict[str, Any]] = {}
  for name, code, rel_dir, reason in args.part:
    if name in parts:
      raise ValueError(f"part {name} given twice")
    if rel_dir is not None and rel_dir != f"{name}_{args.tier}":
      raise ValueError(f"part {name} of {args.tier} cannot use {rel_dir}")
    if (
      code is not None
      and code < 3
      and rel_dir is not None
      and not (deploy_dir / rel_dir / "report.json").is_file()
    ):
      suite["notes"].append(
        f"{args.tier}: {name} report.json missing in {rel_dir}"
      )
      code = 3
    parts[name] = part_entry(code, rel_dir, reason)
  for name, path in args.source_dir:
    if name not in parts:
      raise ValueError(f"source dir for unrecorded part {name}")
    parts[name]["source_dir"] = path
  if entry["status"] != "superseded":
    entry["status"] = "done"
  entry["parts"] = parts
  entry["finished_at"] = iso_z(now)
  entry["exit"] = max(
    (1 if p["skipped_reason"] else p["exit"] for p in parts.values()),
    default=3,
  )
  save(deploy_dir, suite, now)
  return suite


def cmd_schedule(args: argparse.Namespace, now: float) -> dict[str, Any]:
  """Record a timer for a later tier, or why none was set.

  Args:
    args (argparse.Namespace): ``schedule`` options (``--unit`` and
      ``--due-at``, or ``--skip-reason``).
    now (float): Current unix time.

  Returns:
    dict[str, Any]: Saved state.

  Examples:
    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp())
    >>> did = "20261130T120000Z-" + "a" * 12
    >>> ns = argparse.Namespace(
    ...   deploy_dir=d,
    ...   tier="t0",
    ...   deploy_id=did,
    ...   pipeline_image="a" * 64,
    ...   started_at=0,
    ...   deploy_kind="full",
    ...   unit=None,
    ...   note=[],
    ...   checkout_commit=None,
    ... )
    >>> _ = cmd_begin(ns, 100)
    >>> sch = argparse.Namespace(
    ...   deploy_dir=d,
    ...   tier="t1",
    ...   due_at=14400,
    ...   skip_reason=None,
    ...   unit=f"hpcperfstats-deploy-smoke-{did}-t1",
    ... )
    >>> cmd_schedule(sch, 200)["t1"]["unit"].endswith("-t1")
    True
  """
  deploy_dir: Path = args.deploy_dir
  suite = _require(load(deploy_dir), deploy_dir)
  entry = suite[args.tier]
  if args.skip_reason:
    entry.update(status="skipped", unit=None)
    suite["notes"].append(f"{args.tier}: not scheduled: {args.skip_reason}")
  else:
    entry.update(status="scheduled", unit=args.unit, due_at=iso_z(args.due_at))
  save(deploy_dir, suite, now)
  return suite


def cmd_status(args: argparse.Namespace, now: float) -> dict[str, Any]:
  """Refresh overdue tiers, save, and print ``suite.md``.

  Args:
    args (argparse.Namespace): ``status`` options.
    now (float): Current unix time.

  Returns:
    dict[str, Any]: Saved state.

  Examples:
    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp())
    >>> ns = argparse.Namespace(
    ...   deploy_dir=d,
    ...   tier="t0",
    ...   deploy_id="20261130T120000Z-" + "a" * 12,
    ...   pipeline_image="a" * 64,
    ...   started_at=0,
    ...   deploy_kind="interpreter",
    ...   unit=None,
    ...   note=[],
    ...   checkout_commit=None,
    ... )
    >>> _ = cmd_begin(ns, 100)
    >>> cmd_status(argparse.Namespace(deploy_dir=d), 200)["exit"]
    ... # doctest: +ELLIPSIS
    # Deploy smoke 20261130T120000Z-aaaaaaaaaaaa
    ...
    0
  """
  deploy_dir: Path = args.deploy_dir
  suite = _require(load(deploy_dir), deploy_dir)
  save(deploy_dir, suite, now)
  sys.stdout.write(render_markdown(suite))
  return suite


def prune(root: Path, keep: int, current: str | None) -> list[str]:
  """Delete all but the newest ``keep`` deploy dirs under ``root``.

  Only real directories named like a deploy id count (the id starts with
  the UTC start time, so name order is age order); ``current`` is never
  deleted.

  Args:
    root (Path): ``test_runs/deploy_smoke``.
    keep (int): Dirs to keep (>= 1).
    current (str | None): Deploy id that must survive.

  Returns:
    list[str]: Removed deploy ids, oldest first.

  Examples:
    >>> import tempfile
    >>> r = Path(tempfile.mkdtemp())
    >>> for i in range(3):
    ...   (r / f"2026113{i}T000000Z-{'a' * 12}").mkdir()
    >>> prune(r, 2, None)
    ['20261130T000000Z-aaaaaaaaaaaa']
  """
  names = sorted(
    entry.name
    for entry in root.iterdir()
    if DEPLOY_ID_RE.match(entry.name)
    and entry.is_dir()
    and not entry.is_symlink()
  )
  removed = []
  for name in names[: max(0, len(names) - keep)]:
    if name == current:
      continue
    shutil.rmtree(root / name)
    removed.append(name)
  return removed


def cmd_prune(args: argparse.Namespace) -> None:
  """Run ``prune`` and print one line per removed dir.

  Args:
    args (argparse.Namespace): ``prune`` options.

  Returns:
    None

  Examples:
    >>> import tempfile
    >>> ns = argparse.Namespace(
    ...   root=Path(tempfile.mkdtemp()), keep=20, current=None
    ... )
    >>> cmd_prune(ns)
  """
  for name in prune(args.root, args.keep, args.current):
    print(f"suite: pruned {REPORTS_ROOT}/{name}")


def _exit_code(text: str) -> int:
  """Parse an exit code option (0-3).

  Args:
    text (str): Option value.

  Returns:
    int: The code.

  Raises:
    argparse.ArgumentTypeError: Not 0, 1, 2 or 3.

  Examples:
    >>> _exit_code("2")
    2
  """
  if text not in {"0", "1", "2", "3"}:
    raise argparse.ArgumentTypeError(f"exit code must be 0-3, got {text!r}")
  return int(text)


def _part_name(text: str) -> str:
  """Parse a part name.

  Args:
    text (str): Name (``PART_NAME_RE``).

  Returns:
    str: The name.

  Raises:
    argparse.ArgumentTypeError: Not ``PART_NAME_RE``.

  Examples:
    >>> _part_name("listend")
    'listend'
  """
  if not PART_NAME_RE.fullmatch(text):
    raise argparse.ArgumentTypeError(f"bad part name {text!r}")
  return text


def _part_spec(text: str) -> tuple[str, int | None, str | None, str | None]:
  """Parse a ``--part NAME=EXIT[,DIR]`` or ``NAME=skip:REASON`` value.

  ``DIR`` must be ``<NAME>_t<N>`` (a dir inside the deploy dir; ``record``
  checks the tier).

  Args:
    text (str): Option value.

  Returns:
    tuple[str, int | None, str | None, str | None]: Name, exit (None when
    skipped), report dir and skip reason.

  Raises:
    argparse.ArgumentTypeError: Any other shape.

  Examples:
    >>> _part_spec("sync=2,sync_t0")
    ('sync', 2, 'sync_t0', None)
    >>> _part_spec("site=skip:no key, mint one")
    ('site', None, None, 'no key, mint one')
  """
  name, sep, value = text.partition("=")
  if not sep:
    raise argparse.ArgumentTypeError(f"--part needs NAME=..., got {text!r}")
  name = _part_name(name)
  if value.startswith("skip:") and value[5:].strip():
    return name, None, None, value[5:].strip()
  code, _, rel_dir = value.partition(",")
  if rel_dir and not re.fullmatch(rf"{name}_t[012]", rel_dir):
    raise argparse.ArgumentTypeError(f"bad part dir {rel_dir!r} for {name}")
  return name, _exit_code(code), rel_dir or None, None


def _source_spec(text: str) -> tuple[str, str]:
  """Parse a ``--source-dir NAME=PATH`` value.

  Args:
    text (str): Option value; ``PATH`` is checkout-relative under
      ``test_runs/`` (``SOURCE_DIR_RE``).

  Returns:
    tuple[str, str]: Part name and path.

  Raises:
    argparse.ArgumentTypeError: Any other shape.

  Examples:
    >>> _source_spec("site=test_runs/site_smoke/20261130T121500Z")
    ('site', 'test_runs/site_smoke/20261130T121500Z')
  """
  name, _, path = text.partition("=")
  if not SOURCE_DIR_RE.fullmatch(path):
    raise argparse.ArgumentTypeError(f"bad source dir {text!r}")
  return _part_name(name), path


def _commit(text: str) -> str:
  """Parse a git commit option (7-40 lowercase hex).

  Args:
    text (str): Option value.

  Returns:
    str: The commit.

  Raises:
    argparse.ArgumentTypeError: Not 7-40 lowercase hex characters.

  Examples:
    >>> _commit("c0ffee1")
    'c0ffee1'
  """
  if not re.fullmatch(r"[0-9a-f]{7,40}", text):
    raise argparse.ArgumentTypeError(f"bad commit {text!r}")
  return text


def _deploy_id(text: str) -> str:
  """Parse a deploy id option.

  Args:
    text (str): Option value.

  Returns:
    str: The id.

  Raises:
    argparse.ArgumentTypeError: Not ``DEPLOY_ID_RE``.

  Examples:
    >>> _deploy_id("20261130T120000Z-0123456789ab")
    '20261130T120000Z-0123456789ab'
  """
  if not DEPLOY_ID_RE.match(text):
    raise argparse.ArgumentTypeError(f"bad deploy id {text!r}")
  return text


def _image_id(text: str) -> str:
  """Parse a full image ID option.

  Args:
    text (str): Option value.

  Returns:
    str: The 64-hex id.

  Raises:
    argparse.ArgumentTypeError: Not 64 lowercase hex characters.

  Examples:
    >>> _image_id("ab" * 32) == "ab" * 32
    True
  """
  if not re.fullmatch(r"[0-9a-f]{64}", text):
    raise argparse.ArgumentTypeError(f"bad image id {text!r}")
  return text


def build_parser() -> argparse.ArgumentParser:
  """Build the ``suite`` command line parser.

  Returns:
    argparse.ArgumentParser: Parser with one sub-command per action.

  Examples:
    >>> build_parser().parse_args(["prune", "--root", "/r"]).keep
    20
  """
  parser = argparse.ArgumentParser(prog="python3 -m sync_smoke suite")
  sub = parser.add_subparsers(dest="command", required=True)

  begin = sub.add_parser("begin", help="mark a tier running")
  begin.add_argument("--deploy-id", type=_deploy_id, required=True)
  begin.add_argument(
    "--pipeline-image", required=True, type=_image_id, metavar="ID64"
  )
  begin.add_argument("--started-at", type=int, required=True)
  begin.add_argument(
    "--deploy-kind", choices=sorted(DEPLOY_KIND_TIERS), default="full"
  )
  begin.add_argument("--unit")
  begin.add_argument("--note", action="append", default=[])
  begin.add_argument("--checkout-commit", type=_commit)

  record = sub.add_parser("record", help="record a finished tier")
  record.add_argument(
    "--part",
    type=_part_spec,
    action="append",
    default=[],
    metavar="NAME=EXIT[,DIR]|NAME=skip:REASON",
  )
  record.add_argument(
    "--source-dir",
    type=_source_spec,
    action="append",
    default=[],
    metavar="NAME=PATH",
  )

  schedule = sub.add_parser("schedule", help="record a later tier's timer")
  schedule.add_argument("--due-at", type=int)
  schedule.add_argument("--unit")
  schedule.add_argument("--skip-reason")

  sub.add_parser("status", help="refresh overdue tiers and print suite.md")

  prune_p = sub.add_parser("prune", help="keep the newest deploy dirs")
  prune_p.add_argument("--root", type=Path, required=True)
  prune_p.add_argument("--keep", type=int, default=KEEP_DEPLOY_DIRS)
  prune_p.add_argument("--current", type=_deploy_id)

  for name, p in sub.choices.items():
    if name != "prune":
      p.add_argument("--deploy-dir", type=Path, required=True)
    if name in {"begin", "record", "schedule"}:
      p.add_argument("--tier", choices=TIERS, required=True)
  return parser


COMMANDS = {
  "begin": cmd_begin,
  "record": cmd_record,
  "schedule": cmd_schedule,
  "status": cmd_status,
}


def main(argv: list[str] | None = None) -> int:
  """Run one ``suite`` command; print ``suite: exit=<n>`` last.

  Args:
    argv (list[str] | None): Arguments after ``suite``; ``sys.argv[1:]``
      when None.

  Returns:
    int: 0 on success, 3 on bad input or a missing / unreadable state
    (argparse usage errors exit 2 through ``SystemExit``).

  Examples:
    >>> import tempfile
    >>> main(["prune", "--root", tempfile.mkdtemp()])
    suite: exit=0
    0
  """
  args = build_parser().parse_args(argv)
  os.umask(0o077)
  now = time.time()
  if args.command == "prune":
    cmd_prune(args)
    print("suite: exit=0")
    return 0
  if args.command == "schedule" and not args.skip_reason:
    if args.unit is None or args.due_at is None:
      print("suite: schedule needs --unit and --due-at, or --skip-reason")
      return 3
  deploy_dir: Path = args.deploy_dir
  if not deploy_dir.is_dir():
    print(f"suite: no deploy dir {deploy_dir}")
    return 3
  try:
    with locked(deploy_dir):
      suite = COMMANDS[args.command](args, now)
  except (OSError, ValueError) as exc:
    print(f"suite: {exc}")
    return 3
  print(f"suite: exit={suite['exit']}")
  return 0

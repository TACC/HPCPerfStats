#!/usr/bin/env python3
"""Rule-load smoke: every ``.claude/rules`` file with ``paths:`` auto-loads.

For each rule with a ``paths:`` list the script picks one tracked file of the
target checkout that the list matches (greedy cover: a file that matches many
still-uncovered rules is read once for all of them), splits the reads into
sessions under a byte budget of rule text, and runs one headless
``claude -p`` session per batch that Reads each file (``limit`` 1). An
``InstructionsLoaded`` hook and a ``PostToolUse`` ``Read`` hook added with
``--settings`` (this script in ``record`` mode) append every payload with a
timestamp to a JSONL file. A rule passes when some recorded row has
``load_reason`` ``path_glob_match`` for it. The log lists each rule, every
native load the gate matcher did not predict (``EXTRA``), every predicted
first load that did not come from that read (``LATE``), the load latency
after each Read, and ends with ``RULELOAD-OK <n>`` only when every rule
loaded (``RULELOAD-FAIL <missing>/<n>`` plus the missing rules otherwise).

Matching uses the gate's own parser and globs (``hook_rules`` from the
target's ``.claude/hooks/``, or the staged copy before the cut-over), so a
pass also shows that the gate never demands a rule Claude does not load.

Run it only on a throwaway clone with a clean ``CLAUDE_CONFIG_DIR`` that
holds just ``.credentials.json``; the clone must sit outside any session
scratchpad (Claude Code does not load ``CLAUDE.md`` or rules from there).
``--synthesize`` creates an untracked file for a rule whose patterns match
no tracked file (for example ``.plans/**``).

Usage::

  rule_load_smoke.py --target CLONE --config-dir CFG --log LOG
  rule_load_smoke.py record OUT.jsonl   # hook mode (reads the payload)

Attributes:
  RULES_DIR (str): Rule tree, checkout-relative.
  HOOK_DIRS (tuple[str, ...]): Where ``hook_rules.py`` is looked up, in
    order (installed tree, then the staged tree).
  DEFAULT_BUDGET (int): Rule-text bytes one session may load.
  DEFAULT_MAX_READS (int): Reads per session.
  MAX_FILE_BYTES (int): Larger tracked files are not picked as triggers.
  BINARY_SUFFIXES (frozenset[str]): Suffixes never picked as triggers.
  PROMPT_HEAD (str): First lines of each session prompt.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import importlib.util
import json
import os
import re
import shlex
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

RULES_DIR = ".claude/rules"
HOOK_DIRS = (".claude/hooks", "scripts/dev/claude-tree/dot-claude/hooks")
DEFAULT_BUDGET = 300_000
DEFAULT_MAX_READS = 25
MAX_FILE_BYTES = 2_000_000
BINARY_SUFFIXES = frozenset(
  {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".pdf",
    ".gz",
    ".zst",
    ".tar",
    ".zip",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".so",
    ".a",
    ".o",
    ".bin",
    ".pyc",
    ".xz",
    ".bz2",
    ".7z",
    ".jar",
    ".whl",
    ".webp",
    ".svgz",
  }
)
PROMPT_HEAD = (
  "This is an automated rule-load smoke test. Use only the Read tool. Read "
  "each file below with limit 1, one Read call per message, in this order, "
  "and do nothing else (no edits, no other tools, no summaries). When all "
  "Reads are done reply exactly DONE.\n"
)


@dataclass(frozen=True)
class Rule:
  """One rule file with a ``paths:`` list.

  Attributes:
    path (str): Checkout-relative rule file.
    patterns (tuple[str, ...]): Its ``paths:`` globs.
    size (int): File size in bytes (the context it adds when loaded).
  """

  path: str
  patterns: tuple
  size: int


def find_hook_rules(checkout: Path) -> ModuleType:
  """Import the gate's ``hook_rules`` module from a checkout.

  Args:
    checkout (Path): Checkout root searched in :data:`HOOK_DIRS` order.

  Returns:
    ModuleType: The loaded ``hook_rules`` module (``parse_frontmatter_paths``
    and ``glob_match`` are used).

  Raises:
    FileNotFoundError: No ``hook_rules.py`` under any of :data:`HOOK_DIRS`.

  Examples:
    >>> find_hook_rules(Path("."))  # doctest: +SKIP
    <module '_smoke_hook_rules' ...>
  """
  for rel in HOOK_DIRS:
    src = Path(checkout) / rel / "hook_rules.py"
    if src.is_file():
      spec = importlib.util.spec_from_file_location("_smoke_hook_rules", src)
      mod = importlib.util.module_from_spec(spec)
      sys.path.insert(0, str(src.parent))
      try:
        spec.loader.exec_module(mod)
      finally:
        sys.path.remove(str(src.parent))
      return mod
  raise FileNotFoundError(f"no hook_rules.py under {checkout} in {HOOK_DIRS}")


def load_rules(checkout: Path, parse_paths: Callable) -> list[Rule]:
  """Collect every rule under :data:`RULES_DIR` whose frontmatter has paths.

  Args:
    checkout (Path): Checkout root.
    parse_paths (Callable): ``text -> tuple[str, ...] | None`` frontmatter
      parser (the gate's ``parse_frontmatter_paths``).

  Returns:
    list[Rule]: Rules sorted by path; files without ``paths:`` are skipped.

  Examples:
    >>> load_rules(Path("/nonexistent"), lambda t: None)
    []
  """
  out = []
  root = Path(checkout) / RULES_DIR
  for f in sorted(root.rglob("*.md")):
    pats = parse_paths(f.read_text(encoding="utf-8", errors="replace"))
    if pats:
      out.append(
        Rule(f.relative_to(checkout).as_posix(), tuple(pats), f.stat().st_size)
      )
  return out


def tracked_files(checkout: Path) -> list[str]:
  """List tracked regular text files that can serve as read triggers.

  Args:
    checkout (Path): Git checkout root.

  Returns:
    list[str]: Checkout-relative paths, without symlinks, binaries
    (:data:`BINARY_SUFFIXES`) and files over :data:`MAX_FILE_BYTES`.

  Raises:
    subprocess.CalledProcessError: ``git ls-files`` failed.

  Examples:
    >>> "pyproject.toml" in tracked_files(Path("."))  # doctest: +SKIP
    True
  """
  res = subprocess.run(
    ["git", "-C", str(checkout), "ls-files", "-z"],
    capture_output=True,
    check=True,
  )
  out = []
  for raw in res.stdout.split(b"\0"):
    rel = raw.decode("utf-8", "surrogateescape")
    if not rel or Path(rel).suffix.lower() in BINARY_SUFFIXES:
      continue
    p = Path(checkout) / rel
    if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_FILE_BYTES:
      continue
    out.append(rel)
  return out


def matched_rules(rules: list[Rule], rel: str, match: Callable) -> list[Rule]:
  """Return the rules with a pattern that matches one path.

  Args:
    rules (list[Rule]): Candidate rules.
    rel (str): Checkout-relative path.
    match (Callable): ``(pattern, rel) -> bool`` glob matcher.

  Returns:
    list[Rule]: Matching rules in input order.

  Examples:
    >>> r = Rule("a.md", ("docs/*",), 1)
    >>> [x.path for x in matched_rules([r], "docs/x", lambda p, s: True)]
    ['a.md']
  """
  return [r for r in rules if any(match(p, rel) for p in r.patterns)]


def synth_path(pattern: str) -> str | None:
  """Build a concrete file path that a glob should match.

  ``**`` and ``*`` become ``smoke``, ``?`` becomes ``x``, a ``{a,b}`` set
  its first item and a ``[...]`` class its first member; a pattern ending
  in ``/`` or ``**`` gets ``smoke.md`` appended.

  Args:
    pattern (str): One ``paths:`` glob.

  Returns:
    str | None: The path, or None when the pattern cannot be rendered.

  Examples:
    >>> synth_path(".plans/**")
    '.plans/smoke/smoke.md'
    >>> synth_path("docs/how-to/operate/*.md")
    'docs/how-to/operate/smoke.md'
    >>> synth_path("src/{a,b}/x?.py")
    'src/a/xx.py'
  """
  pat = pattern.strip()
  pat = pat[2:] if pat.startswith("./") else pat
  pat = re.sub(r"\{([^{},]*)(?:,[^{}]*)?\}", r"\1", pat.lstrip("/"))
  pat = re.sub(r"\[[!^]?([^\]])[^\]]*\]", r"\1", pat)
  if any(c in pat for c in "{}["):
    return None
  segs = [
    re.sub(r"\*+", "smoke", s).replace("?", "x") for s in pat.split("/") if s
  ]
  if pat.endswith(("/", "**")):
    segs.append("smoke.md")
  return "/".join(segs) or None


def plan_reads(
  rules: list[Rule], files: list[str], match: Callable
) -> tuple[list[tuple[str, list[Rule]]], list[Rule]]:
  """Greedy cover of rules by files (one Read loads many rules).

  Ties go to the shorter, then lexically smaller path.

  Args:
    rules (list[Rule]): Rules to cover.
    files (list[str]): Candidate checkout-relative files.
    match (Callable): ``(pattern, rel) -> bool`` glob matcher.

  Returns:
    tuple[list[tuple[str, list[Rule]]], list[Rule]]: ``(picks,
    uncovered)``; ``picks`` holds ``(file, rules it covers first)`` in pick
    order, ``uncovered`` the rules no file matches.

  Examples:
    >>> a, b = Rule("a.md", ("x/*",), 1), Rule("b.md", ("y",), 1)
    >>> m = lambda p, s: s.startswith(p.rstrip("*"))
    >>> picks, left = plan_reads([a, b], ["x/1", "z"], m)
    >>> [(f, [r.path for r in rs]) for f, rs in picks], [r.path for r in left]
    ([('x/1', ['a.md'])], ['b.md'])
  """
  cover = {}
  for rel in files:
    hit = matched_rules(rules, rel, match)
    if hit:
      cover[rel] = {r.path for r in hit}
  by_path = {r.path: r for r in rules}
  left = set(by_path)
  order = sorted(cover, key=lambda p: (len(p), p))
  picks = []
  while left:
    best = max(order, key=lambda p: len(cover[p] & left), default=None)
    gain = cover[best] & left if best else set()
    if not gain:
      break
    picks.append((best, [by_path[p] for p in sorted(gain)]))
    left -= gain
  return picks, [by_path[p] for p in sorted(left)]


def make_batches(
  picks: list[tuple[str, list[Rule]]], budget: int, max_reads: int
) -> list[list[tuple[str, list[Rule]]]]:
  """Split picks into sessions under a rule-byte budget and a read cap.

  A single pick over the budget gets a batch of its own.

  Args:
    picks (list[tuple[str, list[Rule]]]): Output of :func:`plan_reads`.
    budget (int): Bytes of newly loaded rule text per session.
    max_reads (int): Reads per session.

  Returns:
    list[list[tuple[str, list[Rule]]]]: Batches in pick order.

  Examples:
    >>> p = [("f1", [Rule("a", (), 6)]), ("f2", [Rule("b", (), 6)])]
    >>> [[f for f, _ in b] for b in make_batches(p, 10, 5)]
    [['f1'], ['f2']]
  """
  batches, cur, used = [], [], 0
  for rel, covered in picks:
    size = sum(r.size for r in covered)
    if cur and (used + size > budget or len(cur) >= max_reads):
      batches.append(cur)
      cur, used = [], 0
    cur.append((rel, covered))
    used += size
  if cur:
    batches.append(cur)
  return batches


def build_prompt(files: list[str]) -> str:
  """Compose the session prompt that Reads each file in order.

  Args:
    files (list[str]): Checkout-relative files of one batch.

  Returns:
    str: :data:`PROMPT_HEAD` plus a numbered file list.

  Examples:
    >>> build_prompt(["a.py"]).splitlines()[-1]
    '1. a.py'
  """
  return PROMPT_HEAD + "".join(f"{i}. {f}\n" for i, f in enumerate(files, 1))


def settings_for(record_out: Path, script: Path) -> dict:
  """Build the ``--settings`` JSON that records loads and Reads.

  Args:
    record_out (Path): JSONL file the ``record`` hook appends to.
    script (Path): This script (run as the hook command).

  Returns:
    dict: Hooks for ``InstructionsLoaded`` and ``PostToolUse`` ``Read``.

  Examples:
    >>> s = settings_for(Path("/r.jsonl"), Path("/s.py"))
    >>> sorted(s["hooks"]), s["hooks"]["PostToolUse"][0]["matcher"]
    (['InstructionsLoaded', 'PostToolUse'], 'Read')
  """
  cmd = " ".join(
    shlex.quote(str(x))
    for x in (sys.executable or "python3", script, "record", record_out)
  )
  entry = {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}
  return {
    "hooks": {
      "InstructionsLoaded": [entry],
      "PostToolUse": [dict(entry, matcher="Read")],
    }
  }


def record(out: str, stdin_text: str, now: float | None = None) -> dict:
  """Hook mode: append one payload with a ``_ts`` timestamp to a file.

  Args:
    out (str): JSONL file to append to.
    stdin_text (str): Raw hook payload.
    now (float | None): Timestamp override (tests); default ``time.time()``.

  Returns:
    dict: The row written (an unparseable payload lands in ``_unparsed``).

  Examples:
    >>> import tempfile
    >>> f = tempfile.mktemp()
    >>> record(f, '{"a": 1}', now=2.0)
    {'a': 1, '_ts': 2.0}
  """
  try:
    payload = json.loads(stdin_text or "{}")
  except ValueError:
    payload = stdin_text
  if not isinstance(payload, dict):
    payload = {"_unparsed": payload}
  payload["_ts"] = time.time() if now is None else now
  with open(out, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(payload) + "\n")
  return payload


def parse_records(text: str) -> list[dict]:
  """Parse a record file's JSONL rows, skipping blank and broken lines.

  Args:
    text (str): Record file contents.

  Returns:
    list[dict]: Object rows in file order.

  Examples:
    >>> parse_records('{"a": 1}\\nnot json\\n[1]\\n')
    [{'a': 1}]
  """
  rows = []
  for line in text.splitlines():
    try:
      row = json.loads(line)
    except ValueError:
      continue
    if isinstance(row, dict):
      rows.append(row)
  return rows


def _rel(checkout: Path, fp: str) -> str:
  """Map an absolute payload path to a checkout-relative POSIX path.

  Args:
    checkout (Path): Checkout root.
    fp (str): Path from a hook payload.

  Returns:
    str: The relative path, ``fp`` itself when outside the checkout, or
    ``""`` for an empty input.

  Examples:
    >>> (
    ...   _rel(Path("/c"), "/c/a/b.md"),
    ...   _rel(Path("/c"), "/x"),
    ...   _rel(Path("/c"), ""),
    ... )
    ('a/b.md', '/x', '')
  """
  if not fp:
    return ""
  try:
    return (
      Path(os.path.normpath(fp))
      .relative_to(os.path.normpath(str(checkout)))
      .as_posix()
    )
  except ValueError:
    return fp


def glob_loads(
  rows: list[dict], checkout: Path
) -> list[tuple[str, str, float, str | None]]:
  """Extract the ``path_glob_match`` InstructionsLoaded rows.

  Args:
    rows (list[dict]): Recorded hook payloads.
    checkout (Path): Checkout root (paths are made relative to it).

  Returns:
    list[tuple[str, str, float, str | None]]: ``(rule, trigger, ts,
    agent_id)`` per row, in record order.

  Examples:
    >>> glob_loads(
    ...   [
    ...     {
    ...       "hook_event_name": "InstructionsLoaded",
    ...       "load_reason": "path_glob_match",
    ...       "file_path": "/c/r.md",
    ...       "trigger_file_path": "/c/x.py",
    ...       "_ts": 1,
    ...     }
    ...   ],
    ...   Path("/c"),
    ... )
    [('r.md', 'x.py', 1.0, None)]
  """
  return [
    (
      _rel(checkout, str(r.get("file_path") or "")),
      _rel(checkout, str(r.get("trigger_file_path") or "")),
      float(r.get("_ts") or 0.0),
      r.get("agent_id"),
    )
    for r in rows
    if r.get("hook_event_name") == "InstructionsLoaded"
    and r.get("load_reason") == "path_glob_match"
  ]


def read_times(rows: list[dict], checkout: Path) -> dict[str, float]:
  """Map each Read file to its first PostToolUse timestamp.

  Args:
    rows (list[dict]): Recorded hook payloads.
    checkout (Path): Checkout root.

  Returns:
    dict[str, float]: Checkout-relative file -> first Read ``_ts``.

  Examples:
    >>> read_times(
    ...   [
    ...     {
    ...       "hook_event_name": "PostToolUse",
    ...       "tool_name": "Read",
    ...       "tool_input": {"file_path": "/c/x.py"},
    ...       "_ts": 3,
    ...     }
    ...   ],
    ...   Path("/c"),
    ... )
    {'x.py': 3.0}
  """
  out = {}
  for r in rows:
    if (
      r.get("hook_event_name") == "PostToolUse" and r.get("tool_name") == "Read"
    ):
      fp = str((r.get("tool_input") or {}).get("file_path") or "")
      out.setdefault(_rel(checkout, fp), float(r.get("_ts") or 0.0))
  return out


def evaluate(
  rules: list[Rule],
  files: list[str],
  rows: list[dict],
  checkout: Path,
  match: Callable,
) -> tuple[
  dict[str, str], list[tuple[str, str]], list[tuple[str, str]], list[float]
]:
  """Compare one session's recorded loads with the gate matcher.

  Args:
    rules (list[Rule]): All rules with ``paths:``.
    files (list[str]): The session's files in Read order.
    rows (list[dict]): The session's recorded payloads.
    checkout (Path): Checkout root.
    match (Callable): ``(pattern, rel) -> bool`` glob matcher.

  Returns:
    tuple[dict[str, str], list[tuple[str, str]], list[tuple[str, str]],
    list[float]]: ``(loaded, extra, late, latencies)``: ``loaded`` maps
    rule -> first trigger file; ``extra`` lists ``(rule, trigger)`` native
    loads the matcher does not predict for that trigger; ``late`` lists
    ``(rule, file)`` where the matcher predicts the first load on ``file``
    (a file that was Read) but none came from it; ``latencies`` are seconds
    from each Read's PostToolUse to each load it triggered.

  Examples:
    >>> r = Rule("r.md", ("x.py",), 1)
    >>> rows = [
    ...   {
    ...     "hook_event_name": "PostToolUse",
    ...     "tool_name": "Read",
    ...     "tool_input": {"file_path": "/c/x.py"},
    ...     "_ts": 1.0,
    ...   },
    ...   {
    ...     "hook_event_name": "InstructionsLoaded",
    ...     "_ts": 1.5,
    ...     "load_reason": "path_glob_match",
    ...     "file_path": "/c/r.md",
    ...     "trigger_file_path": "/c/x.py",
    ...   },
    ... ]
    >>> evaluate([r], ["x.py"], rows, Path("/c"), lambda p, s: p == s)
    ({'r.md': 'x.py'}, [], [], [0.5])
  """
  loads = glob_loads(rows, checkout)
  reads = read_times(rows, checkout)
  by_path = {r.path: r for r in rules}
  loaded, extra, lat, by_trigger = {}, [], [], {}
  for rule, trig, ts, _agent in loads:
    loaded.setdefault(rule, trig)
    by_trigger.setdefault(trig, set()).add(rule)
    r = by_path.get(rule)
    if r is None or not any(match(p, trig) for p in r.patterns):
      extra.append((rule, trig))
    if trig in reads:
      lat.append(ts - reads[trig])
  seen, late = set(), []
  for rel in (f for f in files if f in reads):
    for r in matched_rules(rules, rel, match):
      if r.path not in seen:
        seen.add(r.path)
        if r.path not in by_trigger.get(rel, set()):
          late.append((r.path, rel))
  return loaded, extra, late, lat


def run_session(
  idx: int, files: list[str], args: argparse.Namespace, script: Path
) -> list[dict]:
  """Run one headless session that Reads ``files``; return its records.

  Args:
    idx (int): Batch number (names the files under ``args.work_dir``).
    files (list[str]): Checkout-relative files to Read.
    args (argparse.Namespace): Parsed CLI (``target``, ``config_dir``,
      ``work_dir``, ``claude``, ``model``, ``timeout``).
    script (Path): This script, used as the record hook.

  Returns:
    list[dict]: Recorded hook payloads of the session.

  Examples:
    >>> run_session(0, ["a.py"], ns, Path(__file__))  # doctest: +SKIP
    [{'hook_event_name': 'PostToolUse', ...}]
  """
  out_dir = Path(args.work_dir)
  stem = out_dir / f"batch{idx:02d}"
  rec = stem.with_suffix(".records.jsonl")
  rec.unlink(missing_ok=True)
  settings = stem.with_suffix(".settings.json")
  settings.write_text(json.dumps(settings_for(rec, script)))
  cmd = [
    args.claude,
    "-p",
    build_prompt(files),
    "--output-format",
    "stream-json",
    "--verbose",
    "--settings",
    str(settings),
    "--model",
    args.model,
    "--allowedTools",
    "Read",
    "--max-turns",
    str(len(files) * 2 + 6),
  ]
  with (
    open(stem.with_suffix(".stream.jsonl"), "w") as so,
    open(stem.with_suffix(".err"), "w") as se,
  ):
    subprocess.run(
      cmd,
      cwd=str(args.target),
      stdout=so,
      stderr=se,
      timeout=args.timeout,
      env=dict(os.environ, CLAUDE_CONFIG_DIR=str(args.config_dir)),
      check=False,
    )
  time.sleep(2.0)  # InstructionsLoaded hooks are async: let the last land.
  return parse_records(rec.read_text() if rec.exists() else "")


def synthesize(
  target: Path, rules: list[Rule], match: Callable
) -> tuple[list[str], list[Rule]]:
  """Create an untracked fixture file for each rule with no tracked match.

  Args:
    target (Path): Throwaway checkout to write into.
    rules (list[Rule]): Rules no tracked file matches.
    match (Callable): ``(pattern, rel) -> bool`` glob matcher.

  Returns:
    tuple[list[str], list[Rule]]: ``(created paths, rules still without a
    file)``; an existing path is reused, not overwritten.

  Examples:
    >>> synthesize(Path("/tmp"), [], lambda p, s: True)
    ([], [])
  """
  made, still = [], []
  for r in rules:
    cand = next(
      (
        c
        for c in map(synth_path, r.patterns)
        if c and any(match(p, c) for p in r.patterns)
      ),
      None,
    )
    if cand is None:
      still.append(r)
      continue
    p = target / cand
    if not p.exists():
      p.parent.mkdir(parents=True, exist_ok=True)
      p.write_text("rule-load smoke fixture\n")
    if cand not in made:
      made.append(cand)
  return made, still


def latency_line(lat: list[float]) -> str:
  """Summarize load latencies as one log line.

  Args:
    lat (list[float]): Seconds from a Read to each load it triggered.

  Returns:
    str: ``latency ...`` line with n/min/median/p95/max, or ``""``.

  Examples:
    >>> latency_line([0.5, 1.0, 1.5])
    'latency PostToolUse(Read) -> InstructionsLoaded: n=3 min=0.500s median=1.000s p95=1.000s max=1.500s'
  """
  if not lat:
    return ""
  q = sorted(lat)
  p95 = q[int(0.95 * (len(q) - 1))]
  return (
    f"latency PostToolUse(Read) -> InstructionsLoaded: n={len(q)} "
    f"min={q[0]:.3f}s median={statistics.median(q):.3f}s p95={p95:.3f}s "
    f"max={q[-1]:.3f}s"
  )


def main(argv: list[str] | None = None) -> int:
  """CLI entry point: run the smoke, or record one hook payload.

  Args:
    argv (list[str] | None): Arguments without the program name; default
      ``sys.argv[1:]``.

  Returns:
    int: 0 when every rule loaded (or in ``record`` / ``--plan-only``
    mode), 1 otherwise.

  Examples:
    >>> main(
    ...   [
    ...     "--target",
    ...     ".",
    ...     "--config-dir",
    ...     "cfg",
    ...     "--log",
    ...     "l.log",
    ...     "--plan-only",
    ...   ]
    ... )  # doctest: +SKIP
    0
  """
  argv = sys.argv[1:] if argv is None else argv
  if argv[:1] == ["record"] and len(argv) == 2:
    record(argv[1], sys.stdin.read())
    return 0
  ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  ap.add_argument("--target", type=Path, required=True)
  ap.add_argument("--config-dir", type=Path, required=True)
  ap.add_argument("--log", type=Path, required=True)
  ap.add_argument("--work-dir", type=Path, help="default: <log dir>/rule-load")
  ap.add_argument("--model", default="sonnet")
  ap.add_argument("--claude", default="claude")
  ap.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
  ap.add_argument("--max-reads", type=int, default=DEFAULT_MAX_READS)
  ap.add_argument("--jobs", type=int, default=3)
  ap.add_argument("--timeout", type=int, default=900)
  ap.add_argument("--synthesize", action="store_true")
  ap.add_argument("--plan-only", action="store_true")
  args = ap.parse_args(argv)
  args.target = args.target.resolve()
  args.work_dir = (args.work_dir or args.log.parent / "rule-load").resolve()
  args.work_dir.mkdir(parents=True, exist_ok=True)

  hr = find_hook_rules(args.target)
  rules = load_rules(args.target, hr.parse_frontmatter_paths)
  files = tracked_files(args.target)
  picks, uncovered = plan_reads(rules, files, hr.glob_match)
  lines = [
    f"target {args.target}",
    f"rules with paths: {len(rules)}",
    f"tracked candidate files: {len(files)}",
  ]
  if uncovered and args.synthesize:
    made, _still = synthesize(args.target, uncovered, hr.glob_match)
    more, uncovered = plan_reads(uncovered, made, hr.glob_match)
    picks += more
    lines.append("synthesized: " + (", ".join(made) or "none"))
  lines += [
    f"NOFILE {r.path} (patterns: {', '.join(r.patterns)})" for r in uncovered
  ]
  batches = make_batches(picks, args.budget, args.max_reads)
  lines.append(f"reads: {len(picks)} in {len(batches)} session(s)")
  lines += [
    f"batch {i} files: " + ", ".join(f for f, _ in b)
    for i, b in enumerate(batches)
  ]
  if args.plan_only:
    args.log.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0

  script = Path(__file__).resolve()
  with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as ex:
    results = list(
      ex.map(
        lambda ib: run_session(ib[0], [f for f, _ in ib[1]], args, script),
        enumerate(batches),
      )
    )
  loaded, all_lat = {}, []
  for i, (b, rows) in enumerate(zip(batches, results, strict=True)):
    got, extra, late, lat = evaluate(
      rules, [f for f, _ in b], rows, args.target, hr.glob_match
    )
    all_lat += lat
    lines.append(f"batch {i}: {len(b)} reads, {len(got)} path_glob_match loads")
    for rule, trig in got.items():
      loaded.setdefault(rule, (i, trig))
    lines += [
      f"EXTRA {rule} on {trig} (native load the gate matcher misses)"
      for rule, trig in extra
    ]
    lines += [
      f"LATE {rule}: predicted on {rel}, not loaded by that read"
      for rule, rel in late
    ]
  missing = [r for r in rules if r.path not in loaded]
  lines += [
    f"LOADED {r.path} via {loaded[r.path][1]} (batch {loaded[r.path][0]})"
    for r in rules
    if r.path in loaded
  ]
  lines += [f"MISSING {r.path}" for r in missing]
  if all_lat:
    lines.append(latency_line(all_lat))
  if missing:
    lines.append(f"RULELOAD-FAIL {len(missing)}/{len(rules)}")
  else:
    lines.append(f"RULELOAD-OK {len(rules)}")
  args.log.write_text("\n".join(lines) + "\n")
  print(lines[-1])
  return 1 if missing else 0


if __name__ == "__main__":
  raise SystemExit(main())

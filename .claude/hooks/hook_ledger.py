"""Hook-written ledger of what each agent loaded, read, ran and edited.

One JSON object per line at
``<project_dir>/.claude/state/<session_id>/<agent>.jsonl`` (``agent`` = the
payload ``agent_id`` or ``main``). Every row has ``kind`` and ``ts``:
``prompt`` (with ``keywords`` and ``rules`` from the keyword tables),
``read`` (``path``, ``offset``, ``limit``), ``loaded`` (``path``, ``reason``),
``skill`` (``name``), ``bash`` (``command``), ``edit`` (``path``),
``subagent_start`` / ``subagent_stop`` (``agent_type``; SubagentStart /
SubagentStop events, in the subagent's own ledger; a stop has
``background: true`` when the agent only paused for background work it
started that is still live), ``epoch`` (compaction:
earlier rows stop counting) and ``carried`` (the compaction's kept
Read/Skill calls were re-recorded as rows with ``carried: true``).
Stdlib only (python 3.9).
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

STATE_DIR = ".claude/state"
MAIN_AGENT = "main"
# A subagent "running" longer than this with no stop row counts as finished.
SUBAGENT_STALE_S = 7200.0
# A compaction reloads several files; epoch rows this close together are one.
EPOCH_COALESCE_S = 30.0

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")


def _safe(part: str) -> str:
  cleaned = _UNSAFE.sub("_", str(part or "")).lstrip(".")
  return cleaned or "unknown"


def agent_of(payload: dict) -> str:
  """Ledger agent key of a hook payload: its ``agent_id`` or ``main``."""
  return str(payload.get("agent_id") or MAIN_AGENT)


def session_dir(project_dir: Path, session_id: str) -> Path:
  return Path(project_dir) / STATE_DIR / _safe(session_id)


def ledger_path(project_dir: Path, session_id: str, agent: str) -> Path:
  return session_dir(project_dir, session_id) / (_safe(agent) + ".jsonl")


def append(project_dir: Path, session_id: str, agent: str, row: dict) -> None:
  """Append one row (``ts`` added when absent) to an agent's ledger."""
  path = ledger_path(project_dir, session_id, agent)
  path.parent.mkdir(parents=True, exist_ok=True)
  data = dict(row)
  data.setdefault("ts", time.time())
  line = (json.dumps(data, sort_keys=True) + "\n").encode("utf-8")
  fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
  try:
    os.write(fd, line)
  finally:
    os.close(fd)


def _all_rows(path: Path) -> list:
  out = []
  try:
    with open(str(path), encoding="utf-8") as fh:
      for line in fh:
        line = line.strip()
        if not line:
          continue
        try:
          row = json.loads(line)
        except ValueError:
          continue
        if isinstance(row, dict):
          out.append(row)
  except OSError:
    pass
  return out


def rows(
  project_dir: Path, session_id: str, agent: str, since_epoch: bool = True
) -> list:
  """An agent's rows; with ``since_epoch`` only those after the last epoch."""
  data = _all_rows(ledger_path(project_dir, session_id, agent))
  if since_epoch:
    for i in range(len(data) - 1, -1, -1):
      if data[i].get("kind") == "epoch":
        return data[i + 1 :]
  return data


def add_epoch(project_dir: Path, session_id: str, agent: str) -> bool:
  """Start a new epoch unless one began within EPOCH_COALESCE_S.

  Returns True when a row was written.
  """
  now = time.time()
  for row in reversed(rows(project_dir, session_id, agent, since_epoch=False)):
    if row.get("kind") == "epoch":
      if now - float(row.get("ts") or 0.0) < EPOCH_COALESCE_S:
        return False
      break
  append(project_dir, session_id, agent, {"kind": "epoch", "ts": now})
  return True


def loaded_paths(project_dir: Path, session_id: str, agent: str) -> set:
  """Paths with a ``read`` or ``loaded`` row in the current epoch."""
  return {
    str(r.get("path"))
    for r in rows(project_dir, session_id, agent)
    if r.get("kind") in ("read", "loaded") and r.get("path")
  }


def skills_loaded(project_dir: Path, session_id: str, agent: str) -> set:
  """Skill names invoked in the current epoch (``plugin:x`` also gives ``x``)."""
  out = set()
  for r in rows(project_dir, session_id, agent):
    if r.get("kind") == "skill" and r.get("name"):
      name = str(r["name"]).lstrip("/")
      out.add(name)
      out.add(name.split(":")[-1])
  return out


def subagent_states(project_dir: Path, session_id: str) -> dict:
  """``{agent: "running" | "finished"}`` from each ledger's last lifecycle row.

  A subagent is running while its last ``subagent_start`` / ``subagent_stop``
  row is a start (a resumed agent starts again) or a ``background`` stop (it
  waits on its own background work and resumes when that reports), unless
  that row is more than ``SUBAGENT_STALE_S`` older than the session's newest
  ledger row: an agent that crashed or was killed without a stop event (or
  never resumed) then counts as finished, so its edits are checked. Agents
  without lifecycle rows (and the main agent) are absent: their state is
  unknown.
  """
  out = {}
  d = session_dir(project_dir, session_id)
  if not d.is_dir():
    return out
  ledgers = {f.stem: _all_rows(f) for f in sorted(d.glob("*.jsonl"))}
  newest = max(
    (float(r.get("ts") or 0.0) for rs in ledgers.values() for r in rs),
    default=0.0,
  )
  for agent, agent_rows in ledgers.items():
    if agent == MAIN_AGENT:
      continue
    for r in reversed(agent_rows):
      if r.get("kind") in ("subagent_start", "subagent_stop"):
        fresh = newest - float(r.get("ts") or 0.0) <= SUBAGENT_STALE_S
        paused = r.get("background") is True
        running = (r["kind"] == "subagent_start" or paused) and fresh
        out[agent] = "running" if running else "finished"
        break
  return out


def last_prompt_row(project_dir: Path, session_id: str) -> dict:
  """The main ledger's last prompt row (``{}`` if none)."""
  for r in reversed(rows(project_dir, session_id, MAIN_AGENT, since_epoch=False)):
    if r.get("kind") == "prompt":
      return r
  return {}


def last_prompt_ts(project_dir: Path, session_id: str) -> float:
  """Timestamp of the main ledger's last prompt row; 0.0 if none."""
  return float(last_prompt_row(project_dir, session_id).get("ts") or 0.0)


def session_rows_since(
  project_dir: Path, session_id: str, ts: float, kind: str
) -> list:
  """Rows of ``kind`` with ``ts`` >= the given time, across all agents.

  Each returned row carries an extra ``agent`` key naming its ledger.
  """
  out = []
  d = session_dir(project_dir, session_id)
  if not d.is_dir():
    return out
  for f in sorted(d.glob("*.jsonl")):
    for r in _all_rows(f):
      if r.get("kind") == kind and float(r.get("ts") or 0.0) >= ts:
        row = dict(r)
        row.setdefault("agent", f.stem)
        out.append(row)
  out.sort(key=lambda r: float(r.get("ts") or 0.0))
  return out

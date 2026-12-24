"""Tests for the staged Claude Stop gate, plan-write checks and unlazy Stop gate.

Modules under test live in ``.claude/hooks/`` (installed as
``.claude/hooks/``): ``hook_stop.run_stop``, ``hook_plan_checks.plan_write_issues``
and ``unlazy_stop_gate.py``, plus ``dot-claude/scripts/unlazy_scopes.mjs``. Every test builds a
throwaway project (rules, skills, ledger JSONL rows written directly in the documented format)
under ``tmp_path``; ``hook_rules`` and ``hook_ledger`` are the real staged modules.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
STAGED = CHECKOUT / ".claude"
HOOKS = STAGED / "hooks"
sys.path.insert(0, str(HOOKS))

import hook_plan_checks  # noqa: E402
import hook_stop  # noqa: E402

SID = "sess-1"
T0 = time.time() - 10000.0


RULES = {
  ".claude/rules/always.md": "# Always\n\nAlways-on rule.\n",
  ".claude/rules/py-style.md": '---\npaths:\n  - "hpcperfstats/**/*.py"\n---\n# Py\n\nSee @../../docs/ref.md\n',
  ".claude/rules/sync-gate.md": '---\npaths:\n  - "hpcperfstats/**/sync_timedb*.py"\n---\n# Sync\n',
  ".claude/rules/monitor/mon-rule.md": '---\npaths:\n  - "monitor/**"\n---\n# Mon\n',
  ".claude/skills/operator-commands/SKILL.md": (
    '---\nname: operator-commands\ndescription: ops\npaths:\n  - ".plans/**"\n---\n# Ops\n'
  ),
  "docs/ref.md": "# Ref\n",
}


@pytest.fixture
def proj(tmp_path):
  for rel, text in RULES.items():
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text(text)
  return tmp_path


class Ledger:
  """Writes ledger rows (``.claude/state/<sid>/<agent>.jsonl``) with increasing ``ts``."""

  def __init__(self, root: Path):
    self.root = root
    self.t = T0

  def add(self, kind: str, agent: str = "main", **fields) -> None:
    self.t += 1.0
    path = self.root / ".claude" / "state" / SID / f"{agent}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
      fh.write(json.dumps(dict(fields, kind=kind, ts=self.t)) + "\n")

  def read(self, *paths, agent="main") -> None:
    for p in paths:
      self.add("read", agent, path=p, offset=None, limit=None)


@pytest.fixture
def led(proj):
  ledger = Ledger(proj)
  ledger.add("prompt")
  return ledger


def close_msg(
  dispatch="- py-style.md", cleanup=True, edges=3, drop=(), order=None
) -> str:
  parts = {
    "dispatch": f"## Agent rule dispatch\n{dispatch}\n",
    "review": "## Final code review (senior engineer pass)\n"
    + ("Code cleanup pass: ran, tests re-run\n" if cleanup else "Looks fine\n"),
    "post": "## Post-implementation review\n"
    + "".join(
      f"### {h}\n"
      + (
        "".join(f"- case {i}\n" for i in range(edges))
        if h == "Edge cases"
        else "text\n"
      )
      for h in ("Why it works", "Edge cases", "Convention check")
      if h not in drop
    ),
  }
  return "Done.\n\n" + "\n".join(
    parts[k] for k in (order or ("dispatch", "review", "post")) if k not in drop
  )


def stop(proj, msg, active=False):
  payload = {
    "session_id": SID,
    "last_assistant_message": msg,
    "stop_hook_active": active,
    "cwd": str(proj),
  }
  return hook_stop.run_stop(payload, proj)


def reason(out) -> str:
  assert out is not None and out["decision"] == "block"
  return out["reason"]


@pytest.mark.parametrize(
  ("kwargs", "expect"),
  [
    ({}, None),
    ({"drop": ("dispatch",)}, "missing heading `## Agent rule dispatch`"),
    (
      {"drop": ("review",)},
      "missing heading `## Final code review (senior engineer pass)`",
    ),
    ({"drop": ("post",)}, "missing heading `## Post-implementation review`"),
    ({"drop": ("Why it works",)}, "needs `### Why it works`"),
    ({"drop": ("Edge cases",)}, "needs `### Edge cases`"),
    ({"drop": ("Convention check",)}, "needs `### Convention check`"),
    ({"edges": 2}, "`### Edge cases` needs >= 3"),
    ({"cleanup": False}, "`Code cleanup pass:` line"),
    ({"order": ("review", "dispatch", "post")}, "close sections out of order"),
  ],
)
def test_stop_six_sections(proj, led, kwargs, expect):
  led.read(".claude/rules/py-style.md", "docs/ref.md")
  led.add("edit", path="hpcperfstats/app/x.py")
  out = stop(proj, close_msg(**kwargs))
  if expect is None:
    assert out is None
  else:
    assert expect in reason(out)
    assert "Close sequence" in reason(out)


@pytest.mark.parametrize(
  ("edit", "reads", "dispatch", "expect"),
  [
    (
      "hpcperfstats/app/x.py",
      ("py",),
      "N/A: nothing matched",
      "not listed: py-style.md",
    ),
    ("README.md", (), "N/A: no rule matches README.md", None),
    ("README.md", (), "N/A", "N/A with a reason"),
    ("README.md", (), "", "N/A with a reason"),
    ("monitor/src/a.c", ("mon",), "- monitor/mon-rule.md", None),
    (
      "monitor/src/a.c",
      ("mon",),
      "- `.claude/rules/monitor/mon-rule.md`",
      None,
    ),
    (
      "monitor/src/a.c",
      ("mon",),
      "- mon-rule.md",
      "not listed: monitor/mon-rule.md",
    ),
    ("hpcperfstats/app/x.py", (), "- py-style.md", "never loaded by any agent"),
    ("hpcperfstats/app/x.py", ("py-only",), "- py-style.md", "docs/ref.md"),
    ("README.md", (), "- py-style.md", "never loaded by any agent"),
    (".claude/state/x.json", (), "", None),
    ("test_runs/log.txt", (), "", None),
  ],
)
def test_stop_dispatch_and_na(proj, led, edit, reads, dispatch, expect):
  paths = {
    "py": (".claude/rules/py-style.md", "docs/ref.md"),
    "py-only": (".claude/rules/py-style.md",),
    "mon": (".claude/rules/monitor/mon-rule.md",),
  }
  for key in reads:
    led.read(*paths[key])
  led.add("edit", path=edit)
  out = stop(
    proj, close_msg(dispatch=dispatch) if expect or dispatch else "All good."
  )
  if expect is None:
    assert out is None
  else:
    assert expect in reason(out)


@pytest.mark.parametrize(
  ("bash_before_prompt", "bash_after_prompt", "blocked"),
  [
    (None, None, True),
    ("bash tests/run_sync_timedb_regression_battery.sh", None, True),
    (None, "pytest -q tests/test_x.py", True),
    (
      None,
      "cd HPCPerfStats && bash tests/run_sync_timedb_regression_battery.sh",
      False,
    ),
  ],
)
def test_stop_requires_sync_timedb_battery(
  proj, bash_before_prompt, bash_after_prompt, blocked
):
  led = Ledger(proj)
  if bash_before_prompt:
    led.add("bash", command=bash_before_prompt)
  led.add("prompt")
  if bash_after_prompt:
    led.add("bash", command=bash_after_prompt)
  led.read(
    ".claude/rules/py-style.md", "docs/ref.md", ".claude/rules/sync-gate.md"
  )
  led.add("edit", path="hpcperfstats/dbload/sync_timedb_jobs.py")
  out = stop(proj, close_msg(dispatch="- py-style.md\n- sync-gate.md"))
  if blocked:
    assert "run_sync_timedb_regression_battery.sh" in reason(out)
  else:
    assert out is None


def test_stop_counts_subagent_edits(proj):
  led = Ledger(proj)
  led.add(
    "edit", path="hpcperfstats/app/old.py"
  )  # before the prompt: not this turn
  led.add("prompt")
  assert stop(proj, "Answered your question.") is None
  led.add("prompt")
  led.read(".claude/rules/py-style.md", "docs/ref.md", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/x.py")
  text = reason(stop(proj, "Agents finished."))
  assert (
    "hpcperfstats/app/x.py" in text and "hpcperfstats/app/old.py" not in text
  )
  # The subagent's own reads satisfy the ledger check for the main close.
  assert stop(proj, close_msg()) is None


def test_running_subagent_edit_does_not_block_main_stop(proj, led):
  led.add("subagent_start", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/x.py")
  assert stop(proj, "Waiting on the background agent.") is None


def test_stale_running_subagent_edit_blocks_main_stop(proj, led, monkeypatch):
  """A start with no stop past SUBAGENT_STALE_S (crash, TaskStop without a
  stop event) counts as finished, so its edits are checked again."""
  import hook_ledger

  led.add("subagent_start", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/x.py")
  assert stop(proj, "Waiting on the background agent.") is None
  monkeypatch.setattr(hook_ledger, "SUBAGENT_STALE_S", -1.0)
  text = reason(stop(proj, "Waiting on the background agent."))
  assert "hpcperfstats/app/x.py" in text


def test_finished_subagent_edit_blocks_main_stop(proj):
  led = Ledger(proj)
  led.add("prompt")
  led.add("subagent_start", agent="agent-7")
  led.read(".claude/rules/py-style.md", "docs/ref.md", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/x.py")
  assert stop(proj, "Waiting on the background agent.") is None
  # The agent finishes after the main turn ended; the next turn owns the
  # edits it made while running, even those before that turn's prompt.
  led.add("subagent_stop", agent="agent-7")
  led.add("prompt")
  text = reason(stop(proj, "Agent finished."))
  assert "hpcperfstats/app/x.py" in text and "missing heading" in text
  assert stop(proj, close_msg()) is None
  led.add("prompt")
  assert stop(proj, "Next question answered.") is None


def test_finished_subagent_battery_run_covers_its_deferred_edit(proj):
  led = Ledger(proj)
  led.add("prompt")
  led.add("subagent_start", agent="agent-7")
  led.read(
    ".claude/rules/py-style.md",
    "docs/ref.md",
    ".claude/rules/sync-gate.md",
    agent="agent-7",
  )
  led.add("edit", agent="agent-7", path="hpcperfstats/dbload/sync_timedb_x.py")
  led.add(
    "bash",
    agent="agent-7",
    command="tests/run_sync_timedb_regression_battery.sh",
  )
  led.add("subagent_stop", agent="agent-7")
  led.add("prompt")
  assert stop(proj, close_msg(dispatch="- py-style.md\n- sync-gate.md")) is None


def test_resumed_subagent_is_running_again(proj, led):
  led.add("subagent_start", agent="agent-7")
  led.add("subagent_stop", agent="agent-7")
  led.add("subagent_start", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/x.py")
  assert stop(proj, "Waiting on the resumed agent.") is None


def test_subagent_stopped_on_its_background_work_is_running(proj, led):
  """A stop with background work of its own still live (``background``) is a
  pause; the agent resumes when that work reports, and its final stop counts."""
  led.add("subagent_start", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/x.py")
  led.add("subagent_stop", agent="agent-7", background=True)
  assert stop(proj, "Waiting on the background agent.") is None
  led.add("subagent_start", agent="agent-7")
  led.add("subagent_stop", agent="agent-7")
  assert "hpcperfstats/app/x.py" in reason(stop(proj, "Agent finished."))


def test_stale_background_stop_blocks_main_stop(proj, led, monkeypatch):
  import hook_ledger

  led.add("subagent_start", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/x.py")
  led.add("subagent_stop", agent="agent-7", background=True)
  monkeypatch.setattr(hook_ledger, "SUBAGENT_STALE_S", -1.0)
  assert "hpcperfstats/app/x.py" in reason(stop(proj, "Waiting."))


def test_main_edit_blocks_while_a_subagent_runs(proj, led):
  led.add("subagent_start", agent="agent-7")
  led.add("edit", agent="agent-7", path="hpcperfstats/app/y.py")
  led.add("edit", path="hpcperfstats/app/x.py")
  text = reason(stop(proj, "Waiting on the background agent."))
  assert "hpcperfstats/app/x.py" in text
  assert "hpcperfstats/app/y.py" not in text


def test_subagent_edit_without_lifecycle_rows_still_blocks(proj, led):
  led.add("edit", agent="agent-9", path="hpcperfstats/app/x.py")
  assert "hpcperfstats/app/x.py" in reason(stop(proj, "Waiting."))


@pytest.mark.parametrize(
  ("body", "needs_skill"),
  [
    ("podman exec hpcperfstats_db_1 ls", True),
    ("podman-compose -p hpcperfstats ps", True),
    ("docker compose ps", True),
    ("psql -h localhost -c 'select 1'", True),
    ("valkey-cli ping", True),
    ("ssh hpcperfstats02 uptime", True),
    ("ssh c573-002 uptime", True),
    ("ssh login1.vista.tacc.utexas.edu", True),
    ("ls -la /tmp", False),
    ("cat docs/compose_notes.md", False),
  ],
)
def test_operator_block_needs_skill(proj, body, needs_skill):
  led = Ledger(proj)
  led.add("prompt")
  msg = f"Run this:\n\n```bash\n{body}\n```\n"
  out = stop(proj, msg)
  if needs_skill:
    assert "operator-commands" in reason(out)
    led.add("skill", name="operator-commands")
    assert stop(proj, msg) is None
  else:
    assert out is None


def test_operator_block_skill_read_counts(proj):
  led = Ledger(proj)
  led.add("prompt")
  led.read(".claude/skills/operator-commands/SKILL.md", agent="agent-2")
  assert stop(proj, "```bash\npodman ps\n```\n") is None


@pytest.mark.parametrize(
  ("body", "expect"),
  [
    ("cat <<EOF > x\nhi\nEOF", "heredoc"),
    ("python3 - <<'PY'\nprint(1)\nPY", "heredoc"),
    ('grep x <<< "$VAR"', None),
    ("echo " + "a" * 63, None),
    ("echo " + "a" * 64, "over 68 chars"),
  ],
)
def test_stop_rejects_heredoc_and_long_lines(proj, body, expect):
  Ledger(proj).add("prompt")
  out = stop(proj, f"Paste:\n\n```sh\n{body}\n```\n")
  if expect is None:
    assert out is None
  else:
    assert expect in reason(out)
    assert "Close sequence" not in reason(out)


def test_stop_uses_last_assistant_message(proj, led, tmp_path):
  led.read(".claude/rules/py-style.md", "docs/ref.md")
  led.add("edit", path="hpcperfstats/app/x.py")
  transcript = tmp_path / "t.jsonl"
  row = {
    "type": "assistant",
    "message": {"content": [{"type": "text", "text": close_msg()}]},
  }
  transcript.write_text(json.dumps(row) + "\n")
  payload = {
    "session_id": SID,
    "last_assistant_message": "short",
    "transcript_path": str(transcript),
  }
  assert "missing heading" in reason(hook_stop.run_stop(payload, proj))
  payload["last_assistant_message"] = close_msg()
  assert hook_stop.run_stop(payload, proj) is None


def test_completion_words_only_widen(proj):
  led = Ledger(proj)
  led.add("prompt")
  led.read(".claude/rules/py-style.md", "docs/ref.md")
  led.add("edit", path="hpcperfstats/app/x.py")
  for _ in range(hook_stop.MAX_STOP_BLOCKS):
    assert stop(proj, "Working on it.") is not None
  assert (
    stop(proj, "Working on it.") is None
  )  # cap: allowed without a passing close
  led.add("prompt")
  assert stop(proj, "Here is the answer.") is None
  assert "missing heading" in reason(stop(proj, "All fixed and done."))
  assert (
    stop(proj, close_msg()) is None
  )  # a passing close (completion word plus sections)
  led.add("prompt")
  assert stop(proj, "Done.") is None


def test_stop_hook_active_cap(proj, led):
  led.add("edit", path="README.md")
  for n in range(hook_stop.MAX_STOP_BLOCKS):
    assert stop(proj, "x", active=n > 0) is not None
  assert stop(proj, "x", active=True) is None
  state = json.loads(
    (proj / ".claude" / "state" / SID / "stop_blocks.json").read_text()
  )
  assert state["blocks"] == 0
  assert stop(proj, "x", active=True) is not None  # counter restarted
  assert (
    stop(proj, close_msg(dispatch="N/A: no rule matches README.md")) is None
  )
  assert (
    json.loads(
      (proj / ".claude" / "state" / SID / "stop_blocks.json").read_text()
    )["blocks"]
    == 0
  )


def test_stop_fails_open(proj, led, monkeypatch, capsys):
  led.add("edit", path="hpcperfstats/app/x.py")
  broken = types.ModuleType("hook_rules")
  monkeypatch.setitem(sys.modules, "hook_rules", broken)
  assert stop(proj, "x") is None
  assert "[hook_stop] internal error" in capsys.readouterr().err


def test_stop_end_to_end_entry(proj):
  entry = HOOKS / "hpc_claude_hooks.py"
  if not entry.is_file():
    pytest.skip("hpc_claude_hooks.py (leaf-C1) is not staged yet")
  if not (HOOKS / "hook_ledger.py").is_file():
    pytest.skip("hook_ledger.py (leaf-C1) is not staged yet")
  led = Ledger(proj)
  led.add("prompt")
  led.add("edit", path="hpcperfstats/app/x.py")
  payload = {
    "session_id": SID,
    "hook_event_name": "Stop",
    "last_assistant_message": "Done.",
    "stop_hook_active": False,
    "cwd": str(proj),
  }
  env = dict(os.environ, CLAUDE_PROJECT_DIR=str(proj))
  python = (
    "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable
  )
  res = subprocess.run(
    [python, str(entry), "stop"],
    input=json.dumps(payload),
    capture_output=True,
    text=True,
    env=env,
    timeout=30,
  )
  assert res.returncode == 0, res.stderr
  out = json.loads(res.stdout)
  assert out["decision"] == "block"
  assert "missing heading `## Agent rule dispatch`" in out["reason"]


TODOS = (
  "impl",
  "code-cleanup",
  "git-hooks-pre-close",
  "post-implementation-review",
)
DISCOVERY_NOT_NEEDED = "**Status:** `not needed`\n"


def plan(
  todos=TODOS,
  discovery=DISCOVERY_NOT_NEEDED,
  impl="| a | `hpcperfstats/app/x.py` |",
  rules_h="## 5. Rules / docs sync",
  extra="",
) -> str:
  front = (
    "---\nname: p\ntodos:\n"
    + "".join(
      f"  - id: {t}\n    content: x\n    status: pending\n" for t in todos
    )
    + "---\n"
  )
  return (
    front
    + "# P\n\n## Plan disk file (authority - chat does not count)\n\n"
    + "## Operator discovery\n\n"
    + discovery
    + "\n"
    + "## 1. Problem and facts\n\nThe sync_timedb day-close loop is mentioned here only.\n\n"
    + "## 2. Approach\n\n"
    + extra
    + "\n## 3. Testing\n\n"
    + "## 4. Implementation\n\n| Concern | Location |\n| --- | --- |\n"
    + impl
    + "\n\n"
    + rules_h
    + "\n\n## Final code review (mandatory before implementation close)\n\n"
    + "## Post-implementation review (required before close)\n"
  )


def in_progress(*services, findings=True) -> str:
  pending = "".join(
    f"#### {name} - check\n\n```bash\n{body}\n```\n\n"
    for name, body in services
  )
  return (
    "**Status:** `in progress`\n\n### Pending commands\n\n"
    + pending
    + ("### Completed findings\n\n| # |\n" if findings else "")
  )


GOOD_LOGS = (
  "podman-compose -p hpcperfstats logs pipeline 2>&1 | grep -i error | tail -20"
)


@pytest.mark.parametrize(
  ("rel", "text", "expect"),
  [
    (".plans/p.plan.md", plan(), None),
    ("docs/p.plan.md", "", None),
    (".plans/p.plan.md", "", "plan is empty"),
    (
      ".plans/p.plan.md",
      plan(rules_h="## 5. Rule and docs sync"),
      "## 5. Rules / docs sync",
    ),
    (
      ".plans/p.plan.md",
      plan(todos=("impl", "code-cleanup", "post-implementation-review")),
      "git-hooks-pre-close todo",
    ),
    (
      ".plans/p.plan.md",
      plan(
        todos=(
          "git-hooks-pre-close",
          "code-cleanup",
          "post-implementation-review",
        )
      ),
      "out of order",
    ),
    (
      ".plans/p.plan.md",
      plan(todos=(*TODOS, "later")),
      "post-implementation-review must be the last todo",
    ),
    (
      ".plans/p.plan.md",
      plan(impl="| a | `hpcperfstats/dbload/sync_timedb_jobs.py` |"),
      "run-full-battery",
    ),
    (
      ".plans/p.plan.md",
      plan(impl="| a | `hpcperfstats/dbload/sync_timedb_jobs.py` |"),
      "operator-stall-verify-doc",
    ),
    (
      ".plans/p.plan.md",
      plan(
        impl="| a | `hpcperfstats/dbload/sync_timedb_jobs.py` |",
        todos=("run-full-battery", "operator-stall-verify-doc", *TODOS),
      ),
      None,
    ),
    (
      ".plans/p.plan.md",
      plan(
        extra="**Target File & Line Numbers:** `hpcperfstats/x/day_close.py:10-20`\n"
      ),
      "run-full-battery",
    ),
    (
      ".plans/p.plan.md",
      plan(
        impl="Battery green: "
        "`test_runs/day-close-loop-regression-battery-1.log`"
      ),
      None,
    ),
    (".plans/p.plan.md", plan(discovery="no status line\n"), "**Status:**"),
    (
      ".plans/p.plan.md",
      plan(discovery=in_progress(("pipeline", GOOD_LOGS))),
      None,
    ),
    (
      ".plans/p.plan.md",
      plan(discovery=in_progress(("pipeline", GOOD_LOGS), findings=False)),
      "### Completed findings",
    ),
    (
      ".plans/p.plan.md",
      plan(discovery="**Status:** `in progress`\n\n### Completed findings\n"),
      "needs ### Pending commands",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=DISCOVERY_NOT_NEEDED
        + "### Pending commands\n\n```bash\nls\n```\n"
      ),
      "`not needed` but",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery="**Status:** `in progress`\n\n### Pending commands\n\n```bash\nls\n```\n\n### Completed findings\n"
      ),
      "labels",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(
          ("db", "podman exec hpcperfstats_db_1 psql -c 'select 1'")
        )
      ),
      "exec|run|logs",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(("db", "cd /srv/hpc\npodman-compose exec db ls"))
      ),
      "host `cd`",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(
          ("pipeline", "podman-compose logs --tail 50 pipeline | grep x")
        )
      ),
      "--tail/--since",
    ),
    (
      ".plans/p.plan.md",
      plan(discovery=in_progress(("pipeline", "podman-compose logs pipeline"))),
      "pipe to grep",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(
          (
            "pipeline",
            "podman-compose exec pipeline python3 - <<'PY'\nprint(1)\nPY",
          )
        )
      ),
      "heredoc",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(
          ("pipeline", "podman-compose exec pipeline ls /hpcperfstats/archive")
        )
      ),
      "hardcode",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(
          (
            "pipeline",
            "podman-compose exec pipeline python3 -c 'import configparser as c; c.ConfigParser(); archive_dir'",
          )
        )
      ),
      "raw ConfigParser",
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(
          (
            "pipeline",
            "podman-compose exec pipeline python3 -c 'from hpcperfstats.dbload.lib import conf_parser; print(conf_parser.get_archive_dir_path())'",
          )
        )
      ),
      None,
    ),
    (
      ".plans/p.plan.md",
      plan(
        discovery=in_progress(("pipeline", GOOD_LOGS), ("pipeline", GOOD_LOGS))
      ),
      "appears 2 times",
    ),
    (
      ".plans/p.plan.md",
      plan(extra="```bash\npodman-compose -p hpcperfstats exec db ls\n```\n"),
      "outside ## Operator discovery",
    ),
  ],
)
def test_plan_write_checks(rel, text, expect):
  issues = hook_plan_checks.plan_write_issues(rel, text)
  if expect is None:
    assert issues == []
  else:
    assert any(expect in issue for issue in issues), issues


FAKE_UNLAZY = (
  "#!/usr/bin/env python3\nimport json, sys\np = json.load(sys.stdin)\n"
  "print(json.dumps({'decision': 'block', 'reason': 'gates open; cwd=' + p['cwd'] + '.'}))\n"
)


@pytest.mark.parametrize(
  ("message", "allowed"),
  [
    ("Still working.", False),
    ("Shall I commit?", True),
    ("Status.\n\n## Waiting on\n\n- you: approve the commit\n", True),
    ("Status.\n\n## Waiting on\n\n- me: more tests\n", False),
  ],
)
def test_unlazy_stop_gate_project_dir(proj, tmp_path, message, allowed):
  fake = tmp_path / "fake_unlazy.py"
  fake.write_text(FAKE_UNLAZY)
  fake.chmod(0o755)
  env = dict(
    os.environ, CLAUDE_PROJECT_DIR=str(proj), UNLAZY_STOP_HOOK=str(fake)
  )
  payload = {
    "session_id": SID,
    "cwd": str(proj / "hpcperfstats"),
    "last_assistant_message": message,
  }
  res = subprocess.run(
    [sys.executable, str(HOOKS / "unlazy_stop_gate.py")],
    input=json.dumps(payload),
    capture_output=True,
    text=True,
    env=env,
    timeout=30,
  )
  out = json.loads(res.stdout)
  if allowed:
    assert "systemMessage" in out
  else:
    assert out["decision"] == "block"
    assert f"cwd={proj.resolve()}." in out["reason"]
    assert "## Waiting on" in out["reason"]


NO_UNLAZY_BLOCK = "#!/usr/bin/env python3\nprint('{}')\n"


def _plan_text(*statuses):
  todos = "".join(
    f"  - id: step-{i}\n    content: step\n    status: {s}\n"
    for i, s in enumerate(statuses)
  )
  return f"---\nname: p\ntodos:\n{todos}---\n# P\n\nstatus: pending\n"


def _run_gate(proj, tmp_path, message, plan_edited=True, active=False):
  fake = tmp_path / "no_unlazy.py"
  fake.write_text(NO_UNLAZY_BLOCK)
  fake.chmod(0o755)
  plan_path = proj / ".plans" / "p.plan.md"
  edit = {
    "type": "tool_use",
    "name": "Edit",
    "input": {
      "file_path": str(plan_path),
      "old_string": "a",
      "new_string": "b",
    },
  }
  rows = [{"type": "assistant", "message": {"content": [edit]}}]
  transcript = tmp_path / "t.jsonl"
  transcript.write_text("".join(json.dumps(r) + "\n" for r in rows))
  payload = {
    "session_id": SID,
    "cwd": str(proj),
    "transcript_path": str(transcript) if plan_edited else "",
    "last_assistant_message": message,
    "stop_hook_active": active,
  }
  env = dict(
    os.environ, CLAUDE_PROJECT_DIR=str(proj), UNLAZY_STOP_HOOK=str(fake)
  )
  res = subprocess.run(
    [sys.executable, str(HOOKS / "unlazy_stop_gate.py")],
    input=json.dumps(payload),
    capture_output=True,
    text=True,
    env=env,
    timeout=30,
  )
  return json.loads(res.stdout.strip() or "{}")


@pytest.mark.parametrize(
  ("statuses", "message", "kwargs", "blocked"),
  [
    (("completed", "in_progress", "pending"), "Recorded.", {}, True),
    (("completed", "completed"), "Recorded.", {}, False),
    (("pending",), "Which step next?", {}, False),
    (
      ("pending",),
      "Done.\n\n## Waiting on\n\n- you: run the smoke\n",
      {},
      False,
    ),
    (("pending",), "Recorded.", {"plan_edited": False}, False),
    (("pending",), "Recorded.", {"active": True}, False),
  ],
)
def test_stop_gate_blocks_on_open_todos_of_a_plan_this_session_edited(
  proj, tmp_path, statuses, message, kwargs, blocked
):
  (proj / ".plans").mkdir()
  (proj / ".plans" / "p.plan.md").write_text(_plan_text(*statuses))
  out = _run_gate(proj, tmp_path, message, **kwargs)
  if blocked:
    assert out["decision"] == "block"
    assert "step-1, step-2" in out["reason"]
    assert "## Waiting on" in out["reason"]
  else:
    assert out.get("decision") != "block"


def test_unlazy_scopes_lists_project_scopes(tmp_path):
  lib = STAGED / "vendor" / "unlazy" / "scripts" / "lib"
  node = shutil.which("node")
  if not node or not (lib / "gates.mjs").is_file():
    pytest.skip("node or the staged unlazy skill lib is missing")
  (tmp_path / ".unlazy" / "demo" / "gates").mkdir(parents=True)
  (tmp_path / ".unlazy" / "demo" / "GATES.md").write_text("# Gates\n")
  env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path))
  res = subprocess.run(
    [node, str(STAGED / "scripts" / "unlazy_scopes.mjs")],
    capture_output=True,
    text=True,
    env=env,
    timeout=60,
  )
  assert res.returncode == 0, res.stderr
  assert str(tmp_path / ".unlazy" / "demo") in res.stdout


PLAN_CLOSING_TODO_DOCS = (
  "docs/plans/PLAN_TEMPLATE.md",
  ".claude/rules/plan-creation-contract.md",
  ".claude/rules/plan-template-enforcement.md",
  ".claude/rules/plan-completion-gate.md",
  ".claude/rules/monitor/plan-creation-contract.md",
  ".claude/rules/monitor/plan-template-enforcement.md",
  ".claude/rules/monitor/plan-completion-gate.md",
)


@pytest.mark.parametrize("rel", PLAN_CLOSING_TODO_DOCS)
def test_plan_docs_closing_todos_match_plan_hook(rel):
  """Every plan template and plan rule (container and monitor) lists the
  closing todos the plan hook requires, in the hook's order, and none says
  monitor plans skip `git-hooks-pre-close`."""
  text = (CHECKOUT / rel).read_text(encoding="utf-8")
  order = hook_plan_checks.PLAN_CLOSING_TODO_ORDER
  ids = [i for i in hook_plan_checks.TODO_ID_RE.findall(text) if i in order]
  assert tuple(ids[-len(order) :]) == order, f"{rel}: {ids}"
  assert "no `git-hooks-pre-close`" not in text, rel

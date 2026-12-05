"""Offline tests for scripts/dev/rule_load_smoke.py (no network, no claude).

They cover the pieces the headless run depends on: rule discovery through
the gate's own ``hook_rules`` (installed or staged copy), greedy file cover,
byte-budget batching, fixture synthesis, the record hook, record parsing and
the per-session evaluation (loaded, EXTRA, LATE, latency).
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[3]
SCRIPT = CHECKOUT / "scripts/dev/rule_load_smoke.py"
_spec = importlib.util.spec_from_file_location("rule_load_smoke", SCRIPT)
rls = importlib.util.module_from_spec(_spec)
sys.modules["rule_load_smoke"] = rls
_spec.loader.exec_module(rls)

HR = rls.find_hook_rules(CHECKOUT)
MATCH = HR.glob_match


def _rule(path, *patterns, size=10):
  return rls.Rule(path, tuple(patterns), size)


def _git_repo(root: Path, files: dict) -> Path:
  for rel, text in files.items():
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
  subprocess.run(["git", "init", "-q", str(root)], check=True)
  subprocess.run(["git", "-C", str(root), "add", "."], check=True)
  return root


def test_hook_rules_found_in_checkout():
  assert callable(HR.parse_frontmatter_paths) and callable(HR.glob_match)


def test_load_rules_reads_paths_and_skips_always_on(tmp_path):
  _git_repo(
    tmp_path,
    {
      ".claude/rules/a.md": '---\npaths:\n  - "docs/**"\n---\nbody\n',
      ".claude/rules/monitor/m.md": '---\npaths: ["monitor/**"]\n---\n',
      ".claude/rules/always.md": "# no frontmatter\n",
    },
  )
  rules = rls.load_rules(tmp_path, HR.parse_frontmatter_paths)
  assert [(r.path, r.patterns) for r in rules] == [
    (".claude/rules/a.md", ("docs/**",)),
    (".claude/rules/monitor/m.md", ("monitor/**",)),
  ]
  assert rules[0].size == (tmp_path / ".claude/rules/a.md").stat().st_size


def test_tracked_files_skip_binary_symlink_and_untracked(tmp_path):
  _git_repo(tmp_path, {"a.py": "x\n", "img.png": "x", "docs/b.md": "y\n"})
  (tmp_path / "link.py").symlink_to("a.py")
  subprocess.run(["git", "-C", str(tmp_path), "add", "link.py"], check=True)
  (tmp_path / "untracked.py").write_text("z\n")
  assert sorted(rls.tracked_files(tmp_path)) == ["a.py", "docs/b.md"]


def test_gate_globs_single_star_does_not_cross_slash():
  r = _rule("r.md", "docs/*.md")
  assert rls.matched_rules([r], "docs/a.md", MATCH) == [r]
  assert rls.matched_rules([r], "docs/x/a.md", MATCH) == []


def test_plan_reads_greedy_cover_and_uncovered():
  a = _rule("a.md", "docs/**")
  b = _rule("b.md", "docs/how-to/**")
  c = _rule("c.md", "hpcperfstats/**/*.py")
  d = _rule("d.md", ".plans/**")
  files = ["docs/x.md", "docs/how-to/y.md", "hpcperfstats/z.py"]
  picks, left = rls.plan_reads([a, b, c, d], files, MATCH)
  assert [(f, [r.path for r in rs]) for f, rs in picks] == [
    ("docs/how-to/y.md", ["a.md", "b.md"]),
    ("hpcperfstats/z.py", ["c.md"]),
  ]
  assert left == [d]


def test_plan_reads_tie_prefers_shorter_path():
  a = _rule("a.md", "docs/**")
  picks, _ = rls.plan_reads([a], ["docs/long/name.md", "docs/b.md"], MATCH)
  assert picks[0][0] == "docs/b.md"


def test_make_batches_budget_and_read_cap():
  picks = [(f"f{i}", [_rule(f"r{i}", size=40)]) for i in range(5)]
  sizes = [[f for f, _ in b] for b in rls.make_batches(picks, 100, 10)]
  assert sizes == [["f0", "f1"], ["f2", "f3"], ["f4"]]
  capped = [[f for f, _ in b] for b in rls.make_batches(picks, 10**6, 2)]
  assert capped == [["f0", "f1"], ["f2", "f3"], ["f4"]]
  big = [("huge", [_rule("r", size=500)]), ("s", [_rule("t", size=1)])]
  assert [[f for f, _ in b] for b in rls.make_batches(big, 100, 9)] == [
    ["huge"],
    ["s"],
  ]


@pytest.mark.parametrize(
  "pattern",
  [
    ".plans/**",
    ".plans/*.plan.md",
    "docs/how-to/operate/**",
    "**/App.jsx",
    "src/{a,b}/x?.py",
    "monitor/src/[ab]*.c",
    "docs/",
  ],
)
def test_synth_path_matches_its_pattern(pattern):
  out = rls.synth_path(pattern)
  assert out and MATCH(pattern, out), (pattern, out)


def test_synthesize_creates_fixture_once(tmp_path):
  r = _rule("r.md", ".plans/*.plan.md")
  made, still = rls.synthesize(tmp_path, [r, r], MATCH)
  assert made == [".plans/smoke.plan.md"] and still == []
  assert (tmp_path / ".plans/smoke.plan.md").read_text()


def test_build_prompt_numbers_files():
  text = rls.build_prompt(["a.py", "b/c.md"])
  assert text.startswith(rls.PROMPT_HEAD)
  assert text.endswith("1. a.py\n2. b/c.md\n")


def test_settings_record_hooks_point_at_script(tmp_path):
  s = rls.settings_for(tmp_path / "r.jsonl", SCRIPT)
  cmd = s["hooks"]["InstructionsLoaded"][0]["hooks"][0]["command"]
  assert str(SCRIPT) in cmd and cmd.endswith(
    "record " + str(tmp_path / "r.jsonl")
  )
  assert s["hooks"]["PostToolUse"][0]["matcher"] == "Read"


def test_record_cli_appends_rows(tmp_path, monkeypatch):
  out = tmp_path / "r.jsonl"
  for payload in ('{"hook_event_name": "X"}', "garbage"):
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    assert rls.main(["record", str(out)]) == 0
  rows = rls.parse_records(out.read_text())
  assert rows[0]["hook_event_name"] == "X" and "_ts" in rows[0]
  assert rows[1]["_unparsed"] == "garbage"


def _il(rule, trig, ts, agent=None):
  row = {
    "hook_event_name": "InstructionsLoaded",
    "load_reason": "path_glob_match",
    "file_path": "/c/" + rule,
    "trigger_file_path": "/c/" + trig,
    "_ts": ts,
  }
  if agent:
    row["agent_id"] = agent
  return row


def _read(f, ts):
  return {
    "hook_event_name": "PostToolUse",
    "tool_name": "Read",
    "tool_input": {"file_path": "/c/" + f},
    "_ts": ts,
  }


def test_parse_records_skips_bad_lines():
  text = json.dumps(_read("a", 1)) + "\n\n{bad\n" + json.dumps([1]) + "\n"
  assert rls.parse_records(text) == [_read("a", 1)]


def test_evaluate_loaded_extra_late_latency():
  a = _rule("ra.md", "docs/**")
  b = _rule("rb.md", "docs/x.md")
  c = _rule("rc.md", "src/**")
  rows = [
    _read("docs/x.md", 10.0),
    _il("ra.md", "docs/x.md", 10.5),
    _il("rc.md", "docs/x.md", 10.7),  # loaded on a file its globs miss
    {
      "hook_event_name": "InstructionsLoaded",
      "load_reason": "session_start",
      "file_path": "/c/rb.md",
      "_ts": 1.0,
    },
  ]
  loaded, extra, late, lat = rls.evaluate(
    [a, b, c], ["docs/x.md", "never-read.py"], rows, Path("/c"), MATCH
  )
  assert loaded == {"ra.md": "docs/x.md", "rc.md": "docs/x.md"}
  assert extra == [("rc.md", "docs/x.md")]
  assert late == [("rb.md", "docs/x.md")]
  assert lat == pytest.approx([0.5, 0.7])


def test_evaluate_rule_loaded_once_per_session_is_not_late():
  a = _rule("ra.md", "docs/**")
  rows = [
    _read("docs/1.md", 1),
    _il("ra.md", "docs/1.md", 2),
    _read("docs/2.md", 3),
  ]
  _, extra, late, _ = rls.evaluate(
    [a], ["docs/1.md", "docs/2.md"], rows, Path("/c"), MATCH
  )
  assert extra == [] and late == []


def test_glob_loads_keeps_agent_id():
  rows = [_il("r.md", "x.py", 1, agent="a1")]
  assert rls.glob_loads(rows, Path("/c")) == [("r.md", "x.py", 1.0, "a1")]


def test_latency_line_and_empty():
  assert rls.latency_line([]) == ""
  assert "n=2 min=0.100s" in rls.latency_line([0.1, 0.3])


def test_plan_only_main_on_fixture_repo(tmp_path):
  hooks = tmp_path / ".claude/hooks"
  hooks.mkdir(parents=True)
  for f in Path(HR.__file__).parent.glob("*.py"):
    (hooks / f.name).write_text(f.read_text())
  _git_repo(
    tmp_path,
    {
      ".claude/rules/a.md": '---\npaths:\n  - "docs/**"\n---\n',
      ".claude/rules/p.md": '---\npaths:\n  - ".plans/**"\n---\n',
      "docs/x.md": "x\n",
    },
  )
  log = tmp_path / "out.log"
  rc = rls.main(
    [
      "--target",
      str(tmp_path),
      "--config-dir",
      str(tmp_path),
      "--log",
      str(log),
      "--plan-only",
      "--synthesize",
    ]
  )
  text = log.read_text()
  assert rc == 0
  assert "rules with paths: 2" in text
  assert "synthesized: .plans/smoke/smoke.md" in text
  assert "reads: 2 in 1 session(s)" in text
  assert "NOFILE" not in text

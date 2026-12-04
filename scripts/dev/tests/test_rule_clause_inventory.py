"""Unit tests of the rule clause splitter (scripts/dev/rule_clause_inventory.py).

Small fixture strings only; the live-source completeness and freeze checks
are in hpcperfstats/tests/test_rule_clause_map.py.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "rule_clause_inventory.py"
_spec = importlib.util.spec_from_file_location("rule_clause_inventory", _SCRIPT)
rci = importlib.util.module_from_spec(_spec)
sys.modules["rule_clause_inventory"] = rci
_spec.loader.exec_module(rci)


def _kinds(text: str) -> list[tuple[str, str]]:
  return [(b.block, rci.normalize(b.text)) for b in rci.split_markdown(text)]


def test_bullets_and_lazy_continuation():
  text = "# H\n\n- one\n  two\n- three\nlazy\n"
  assert _kinds(text) == [("bullet", "- one two"), ("bullet", "- three lazy")]


def test_nested_bullets_are_own_units_and_keep_heading():
  text = "## Sec\n- outer\n  - inner a\n  - inner b\n- next\n"
  blocks = rci.split_markdown(text)
  assert [rci.normalize(b.text) for b in blocks] == [
    "- outer",
    "- inner a",
    "- inner b",
    "- next",
  ]
  assert {b.heading for b in blocks} == {"Sec"}
  assert [b.line for b in blocks] == [2, 3, 4, 5]


def test_indented_paragraph_after_blank_stays_in_item():
  text = "1. step\n\n   more of step\n\nafter\n"
  assert _kinds(text) == [
    ("numbered", "1. step more of step"),
    ("paragraph", "after"),
  ]


def test_numbered_items():
  text = "1. a\n2) b\n10. c\n"
  assert [k for k, _ in _kinds(text)] == ["numbered"] * 3


def test_table_header_and_separator_skipped():
  text = "| Don't | Do |\n|---|:---:|\n| x | y |\n| z | w |\n\npara\n"
  blocks = rci.split_markdown(text)
  assert [(b.block, b.text) for b in blocks] == [
    ("table-row", "| x | y |"),
    ("table-row", "| z | w |"),
    ("paragraph", "para"),
  ]
  assert blocks[0].context == "| Don't | Do |"


def test_two_tables_each_skip_their_header():
  text = "| A |\n|---|\n| 1 |\n\n| B |\n|---|\n| 2 |\n"
  assert [b.text for b in rci.split_markdown(text)] == ["| 1 |", "| 2 |"]


def test_code_fence_is_one_unit_with_blank_and_hash_lines():
  text = "# Head\n```bash\n# not a heading\n\necho hi\n```\n- after\n"
  blocks = rci.split_markdown(text)
  assert [b.block for b in blocks] == ["code", "bullet"]
  assert blocks[0].text == "```bash\n# not a heading\n\necho hi\n```"
  assert blocks[0].heading == "Head"
  assert blocks[1].heading == "Head"


def test_unclosed_fence_runs_to_eof():
  blocks = rci.split_markdown("```\na\n\nb")
  assert len(blocks) == 1
  assert blocks[0].text == "```\na\n\nb"


def test_longer_fence_needs_longer_closer():
  text = "````\n```\ninner\n```\n````\nx\n"
  blocks = rci.split_markdown(text)
  assert [b.block for b in blocks] == ["code", "paragraph"]


def test_paragraphs_split_on_blank_and_heading():
  text = "a\nb\n\nc\n## H2\nd\n---\ne\n"
  blocks = rci.split_markdown(text)
  assert [(rci.normalize(b.text), b.heading) for b in blocks] == [
    ("a b", ""),
    ("c", ""),
    ("d", "H2"),
    ("e", "H2"),
  ]


def test_blockquote_is_paragraph():
  assert _kinds("> quoted law\n> more\n") == [
    ("paragraph", "> quoted law > more")
  ]


def test_frontmatter_keys_are_units():
  text = "---\ndescription: d\nglobs: a,b\nalwaysApply: false\n---\n# T\nbody\n"
  blocks = rci.split_markdown(text)
  assert [(b.block, b.text) for b in blocks] == [
    ("frontmatter", "description: d"),
    ("frontmatter", "globs: a,b"),
    ("frontmatter", "alwaysApply: false"),
    ("paragraph", "body"),
  ]
  assert blocks[0].heading == "(frontmatter)"


def test_heading_emphasis_stripped():
  blocks = rci.split_markdown("## **Bold** head\nx\n")
  assert blocks[0].heading == "Bold head"


def test_collision_suffix_is_positional():
  units = rci.split_source("r.mdc", "- same\n- other\n- same\n-  same\n")
  ids = [u.unit_id for u in units]
  base = ids[0]
  assert ids[2] == base + "#2"
  assert ids[3] == base + "#3"
  assert ids[1] != base
  assert base == "r.mdc:" + rci.sha256_text("- same")[:8]


def test_id_ignores_whitespace_only_changes():
  a = rci.split_source("s", "- a  b\n  c\n")[0]
  b = rci.split_source("s", "- a b c\n")[0]
  assert a.unit_id == b.unit_id
  assert a.text_sha256 == b.text_sha256


def test_deterministic():
  text = "# A\n- x\n| h |\n|-|\n| r |\n```\nc\n```\npara\n"
  assert rci.split_source("s", text) == rci.split_source("s", text)


def test_excerpt_escaped_and_bounded():
  assert rci.excerpt("a\tb\nc\\") == "a\\tb\\nc\\\\"
  long = rci.excerpt("y" * 500)
  assert len(long) == rci.EXCERPT_MAX
  assert long.endswith("...")


@pytest.mark.parametrize(
  ("block", "text", "heading", "context", "want"),
  [
    ("bullet", "- Use CreatePlan first", "", "", "cursor-plumbing"),
    ("bullet", "- copy hooks.json to .cursor/", "", "", "cursor-plumbing"),
    ("paragraph", "On 2026-11-23 the line wrapped.", "", "", "narrative"),
    ("paragraph", "Commit dbf1ffbf2 broke ingest.", "", "", "narrative"),
    ("paragraph", "Commit dbf1ffbf2 is the base.", "", "", "contract"),
    ("code", "```\nrm -rf x\n```", "", "", "example"),
    ("bullet", "- e.g. run make check", "", "", "example"),
    ("table-row", "| x | y |", "", "| Don't | Do |", "anti-pattern"),
    ("bullet", "- **Don't** paste twice", "", "", "anti-pattern"),
    ("paragraph", "Text", "Anti-pattern - heredoc", "", "anti-pattern"),
    ("bullet", "- You MUST read it", "", "", "law"),
    ("bullet", "- Do not commit", "", "", "law"),
    ("paragraph", "This is non-negotiable.", "", "", "law"),
    ("numbered", "1. Run the tests", "", "", "procedure"),
    ("numbered", "1. Never skip the tests", "", "", "law"),
    ("bullet", "- Tests live in tests/", "", "", "contract"),
  ],
)
def test_kind_auto_samples(block, text, heading, context, want):
  assert rci.kind_auto(block, text, heading, context) == want


def test_kind_auto_values_closed():
  for text in ("x", "MUST", "1. a", "e.g. b", "| Don't |"):
    assert rci.kind_auto("bullet", text) in rci.KIND_VALUES


def test_python_messages_criterion():
  src = (
    '"""Module docstring that is long enough to count as words here."""\n'
    "import re\n"
    'PAT = re.compile(r"this is a long regex literal with many words in it")\n'
    "def f(rel):\n"
    '  """Docstring of f that is long enough to be counted as prose."""\n'
    '  short = "too short"\n'
    '  return f"BLOCKED: editing `{rel}` needs the rules Read first" + (\n'
    '    " and then retry the edit after reading every listed rule."\n'
    "  )\n"
    'MSG = "A module constant message with plenty of words in it."\n'
  )
  blocks = rci.split_python_messages(src)
  assert [(b.heading, b.text) for b in blocks] == [
    ("f", "BLOCKED: editing `{rel}` needs the rules Read first"),
    ("f", " and then retry the edit after reading every listed rule."),
    ("MSG", "A module constant message with plenty of words in it."),
  ]
  assert all(b.block == "hook-message" for b in blocks)


def test_implicit_concatenation_is_one_literal():
  src = 'X = ("first half of a message, " "second half of the same message")\n'
  blocks = rci.split_python_messages(src)
  assert len(blocks) == 1
  assert blocks[0].text.startswith("first half")


def _fake_checkout(tmp_path: Path) -> tuple[Path, Path]:
  ws = tmp_path / "ws"
  co = ws / "co"
  for tree in rci.RULE_TREES:
    (co / tree).mkdir(parents=True)
    (co / tree / "a.mdc").write_text("---\nglobs: x\n---\n# A\n- MUST x\n")
    (co / tree / "RULES_README.md").write_text("# R\npara\n")
  (co / "docs/plans").mkdir(parents=True)
  (co / "docs/plans/PLAN_TEMPLATE.md").write_text("# P\n> rule\n")
  (co / "cursor-hooks").mkdir()
  (co / "cursor-hooks/hpc_claude_hooks.py").write_text(
    "def cmd_prompt():\n  return 'Read every triggered rule before editing.'\n"
    "def _private():\n  pass\n"
  )
  (co / "cursor-hooks/hpc_hook_lib.py").write_text("def emit_deny():\n  pass\n")
  (co / "cursor-hooks/check-x.py").write_text("def main():\n  return 0\n")
  (co / "cursor-hooks/check-nomain.py").write_text("X = 1\n")
  (ws / ".claude").mkdir()
  (ws / "CLAUDE.md").write_text("- Never end a turn early\n")
  (ws / ".claude/cursor-agent-requested.md").write_text("- `x.mdc` - y\n")
  return co, ws


def test_write_then_check_and_review_columns_kept(tmp_path):
  co, ws = _fake_checkout(tmp_path)
  args = ["--checkout", str(co), "--workspace", str(ws)]
  assert rci.main(["--check", *args]) == 1
  assert rci.main(["--write", *args]) == 0
  assert rci.main(["--check", *args]) == 0
  hist = co / rci.HISTORY_DIR
  header, rows = rci.read_tsv(hist / rci.MAP_NAME)
  assert tuple(header) == rci.MAP_HEADER
  assert {r["kind"] for r in rows} == {"pending"}
  assert {r["destination"] for r in rows} == {"pending"}
  # A reviewed row survives --write while its text is unchanged.
  text = (hist / rci.MAP_NAME).read_text()
  first = rows[0]["unit_id"]
  lines = text.splitlines()
  for i, line in enumerate(lines):
    if line.startswith(first + "\t"):
      cols = line.split("\t")
      cols[4:7] = ["law", "rule", ".claude/rules/a.md"]
      lines[i] = "\t".join(cols)
  (hist / rci.MAP_NAME).write_text("\n".join(lines) + "\n")
  assert rci.main(["--check", *args]) == 0
  assert rci.main(["--write", *args]) == 0
  kept = {r["unit_id"]: r for r in rci.read_tsv(hist / rci.MAP_NAME)[1]}
  assert kept[first]["destination"] == "rule"
  # The parity list holds public defs and check-*.py mains only.
  _h, parity = rci.read_tsv(hist / rci.PARITY_NAME)
  assert [(r["function"], r["module"]) for r in parity] == [
    ("main", "cursor-hooks/check-x.py"),
    ("cmd_prompt", "cursor-hooks/hpc_claude_hooks.py"),
    ("emit_deny", "cursor-hooks/hpc_hook_lib.py"),
  ]
  # Ledgers are seeded once and never rewritten.
  sc = hist / rci.SCOPE_CHANGES_NAME
  assert len(rci.read_tsv(sc)[1]) == len(rci.SCOPE_CHANGES_SEED)
  sc.write_text(sc.read_text() + "x\tb\ta\tr\t\t2026-12-03\n")
  assert rci.main(["--write", *args]) == 0
  assert len(rci.read_tsv(sc)[1]) == len(rci.SCOPE_CHANGES_SEED) + 1


def test_check_flags_changed_source(tmp_path):
  co, ws = _fake_checkout(tmp_path)
  args = ["--checkout", str(co), "--workspace", str(ws)]
  assert rci.main(["--write", *args]) == 0
  (ws / "CLAUDE.md").write_text("- Never end a turn early!\n")
  assert rci.main(["--check", *args]) == 1


def test_missing_source_exit_2(tmp_path):
  co, ws = _fake_checkout(tmp_path)
  (ws / "CLAUDE.md").unlink()
  assert (
    rci.main(["--check", "--checkout", str(co), "--workspace", str(ws)]) == 2
  )

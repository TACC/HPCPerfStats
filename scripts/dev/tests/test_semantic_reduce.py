"""Tests of the meaning-preserving token reduction (semantic_reduce.py).

Each transform, protection of code spans / fences / frontmatter / HTML
comments, idempotence, canonical equality, and negative controls: a
changed word, digit, path or code span must break equivalence.
"""

from __future__ import annotations

import doctest
import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "semantic_reduce.py"
_spec = importlib.util.spec_from_file_location("semantic_reduce", _SCRIPT)
sr = sys.modules.setdefault(
  "semantic_reduce", importlib.util.module_from_spec(_spec)
)
if not hasattr(sr, "reduce"):
  _spec.loader.exec_module(sr)

EM = "\u2014"
SAMPLE = (
  "---\n"
  'description: "keep **this** \u2014 too"\n'
  "---\n"
  "# Title\n"
  "\n"
  "**Activation:** read `log \u2014 **x**` first \u2192 then act.  \n"
  "\n"
  "\n"
  "\n"
  "| Col  |   Other |\n"
  "|:-----|-------:|\n"
  "| `a  |  b` |  two   words |\n"
  "\n"
  "```bash\n"
  'echo "**keep** \u2014 \u2192"   \n'
  "\n"
  "\n"
  "```\n"
  "<!-- note **kept** \u2014 -->\n"
  "Use ``x_y`` and globs docs/** or **/tests/ plus __init__.py.\n"
)


def test_emphasis_removed_single_star_and_globs_kept():
  assert sr.reduce("**Must** do __two words__.\n") == "Must do two words.\n"
  assert sr.reduce("a *b* c\n") == "a *b* c\n"
  for keep in (
    "docs/** and **/x\n",
    "use __init__ and __name__ == x\n",
    "ranks **1**/**6** here\n",
    "**404**s and a**b**\n",
    "\\*\\*not\\*\\*\n",
  ):
    assert sr.reduce(keep) == keep


def test_emphasis_spans_code_span():
  assert sr.reduce("**read `a` first**\n") == "read `a` first\n"


def test_double_backtick_span():
  assert sr.reduce("``x``\n") == "`x`\n"
  assert sr.reduce("`` x y ``\n") == "`x y`\n"
  assert sr.reduce("`` `t` ``\n") == "`` `t` ``\n"
  assert sr.reduce("`a``b`\n") == "`a``b`\n"


def test_table_padding():
  got = sr.reduce("|  a  |b|\n|:--|--:|\n| 1   |   x  y |\n")
  assert got == "| a | b |\n| --- | --- |\n| 1 | x y |\n"
  assert sr.reduce("| a | b |\n") == "| a | b |\n"
  assert sr.reduce("|a  |  b|\nnot a table\n") == "|a  |  b|\nnot a table\n"


def test_table_cell_code_span_pipe_and_padding_kept():
  src = "| x | y |\n|---|---|\n| `a  |  b` |  c |\n"
  assert sr.reduce(src) == "| x | y |\n| --- | --- |\n| `a  |  b` | c |\n"


def test_table_code_span_never_crosses_rows():
  """Regression: an unmatched backtick in one row paired with the next row.

  The whole run of rows was then protected and left unreduced (found in
  the operator-commands podman-compose reference table).
  """
  src = "| a | `x |\n|---|---|\n| **b** | `y` |\n"
  assert sr.reduce(src) == "| a | `x |\n| --- | --- |\n| b | `y` |\n"


def test_whitespace_and_blank_lines():
  assert sr.reduce("a  \n\n\n\nb\t\n") == "a\n\nb\n"
  assert sr.reduce("a\n\n\n```\nx\n```\n\n\n\nb\n") == (
    "a\n\n```\nx\n```\n\nb\n"
  )


@pytest.mark.parametrize(
  ("glyph", "ascii_"),
  sorted(sr.GLYPHS.items()),
)
def test_glyphs_mapped_in_prose(glyph, ascii_):
  assert sr.reduce(f"a {glyph} b\n") == f"a {ascii_} b\n"


def test_code_span_fence_frontmatter_comment_protected():
  out = sr.reduce(SAMPLE)
  assert "`log \u2014 **x**`" in out
  assert 'echo "**keep** \u2014 \u2192"   \n\n\n```' in out
  assert 'description: "keep **this** \u2014 too"' in out
  assert "<!-- note **kept** \u2014 -->" in out
  assert "Activation: read" in out and "-> then act.\n\n| Col |" in out
  assert "| `a  |  b` | two words |" in out
  assert "Use `x_y` and globs docs/** or **/tests/ plus __init__.py." in out


def test_multiline_comment_and_code_span_protected():
  src = "a <!-- x\n\n**y**  \n--> b `c\n**d** \u2014` e\n"
  assert sr.reduce(src) == src


def test_unclosed_fence_runs_to_end():
  src = "```\n**a** \u2014\n"
  assert sr.reduce(src) == src


def test_idempotent():
  once = sr.reduce(SAMPLE)
  assert sr.reduce(once) == once


def test_canonical_equality():
  assert sr.canonical(SAMPLE) == sr.canonical(sr.reduce(SAMPLE))
  assert sr.equivalent(SAMPLE, sr.reduce(SAMPLE))
  row = "|  a | `b` |"
  assert sr.canonical(row) == sr.canonical(sr.reduce(row)) == "|a|`b`|"


def test_canonical_fragment_matches_inside_reduced_document():
  doc = sr.canonical(sr.reduce(SAMPLE))
  for unit in ("|:-----|-------:|", "**Activation:** read `log"):
    assert sr.canonical(unit) in doc


@pytest.mark.parametrize(
  ("old", "new"),
  [
    ("then act", "then acts"),
    ("Title", "Tittle"),
    ("two   words", "two   wordz"),
    ("docs/**", "doc/**"),
    ("docs/**", "docs/*"),
    ("`log \u2014 **x**`", "`log - **x**`"),
    ("`log \u2014 **x**`", "`log \u2014 x`"),
    ("echo", "echp"),
    ("``x_y``", "``x_z``"),
    ("__init__", "init"),
    ("keep **this**", "keep this"),
    ("<!-- note **kept**", "<!-- note kept"),
  ],
)
def test_negative_controls(old, new):
  assert old in SAMPLE
  changed = SAMPLE.replace(old, new, 1)
  assert not sr.equivalent(SAMPLE, changed)
  assert not sr.equivalent(SAMPLE, sr.reduce(changed))
  assert sr.canonical(SAMPLE) != sr.canonical(changed)


@pytest.mark.parametrize(
  ("a", "b"),
  [("version 3.10", "version 3.11"), ("path a/b.py", "path a/c.py")],
)
def test_negative_controls_digit_and_path(a, b):
  assert sr.canonical(a) != sr.canonical(b)
  assert not sr.equivalent(a, b)


def test_skeleton_witness_catches_token_join():
  assert sr.skeleton("**404**s") != sr.skeleton("404s")


def test_placeholder_char_rejected():
  with pytest.raises(ValueError, match="placeholder"):
    sr.reduce("a \ue000 b\n")


def test_apply_keeps_first_pre_copy(tmp_path):
  staged, pre = tmp_path / "s", tmp_path / "pre"
  (staged / "rules").mkdir(parents=True)
  f = staged / "rules" / "a.md"
  f.write_text("**x** \u2014 y\n", encoding="utf-8")
  assert sr.apply([f], staged, pre) == 1
  assert sr.apply([f], staged, pre) == 0
  assert (pre / "rules/a.md").read_text(encoding="utf-8") == "**x** \u2014 y\n"
  assert f.read_text(encoding="utf-8") == "x - y\n"


def test_module_doctests_pass():
  """The pre-push doctest stage runs these; a dead import fails them there."""
  result = doctest.testmod(sr)
  assert result.attempted and not result.failed, result


def test_staged_tree_is_reduced():
  """Every non-vendored staged rule and skill is a fixed point."""
  for rel in sr.staged_files():
    text = (sr.STAGED / rel).read_text(encoding="utf-8")
    assert sr.reduce(text) == text, rel

#!/usr/bin/env python3
"""Meaning-preserving token reduction for staged Claude rules and skills.

:func:`reduce` applies presentation-only transforms to Markdown prose and
never touches inline code spans, fenced code blocks, YAML frontmatter or
HTML comments:

- ``**x**`` emphasis markers are removed (a single ``*`` is kept: it can be
  a glob; a ``**`` touching ``/``, as in ``docs/**``, is never a marker);
  ``__x y__`` markers are removed only when the inner text holds
  whitespace, so dunders such as ``__init__`` stay intact;
- a double-backtick span whose content has no backtick becomes a
  single-backtick span with the same content;
- Markdown table padding is collapsed (separator row ``| --- | --- |``,
  one space around each cell, no padding runs);
- trailing whitespace is stripped and runs of blank lines become one;
- typographic glyphs map to ASCII (see :data:`GLYPHS`).

No word is changed, moved or deleted, and the transform is idempotent.
:func:`canonical` is the normal form that erases exactly those
differences (plus whitespace), so ``canonical(t) == canonical(reduce(t))``
for every ``t`` while any change to a word, number, path or code span
shows. :func:`equivalent` adds an independent witness: the alphanumeric
token sequence and the code contents must match too.

``--verify-tree`` proves the staged tree: each staged rule/skill file is
compared with its source (a fresh, unreduced converter run for untriaged
files; the pre-reduction copy under :data:`PRE_DIR` for triaged and
hand-made files). ``--apply`` saves pre-copies and reduces files in place.

Attributes:
  CHECKOUT (Path): Git checkout root (two levels above this script).
  STAGED (Path): Staged ``.claude`` tree (``claude-tree/dot-claude``).
  PRE_DIR (Path): Pre-reduction copies of triaged and hand-made files.
  VENDORED (frozenset[str]): Skill dirs copied verbatim from upstream;
    never reduced and not verified here.
  GLYPHS (dict[str, str]): Typographic glyph to ASCII replacement.
  _GLYPH_TABLE (dict[int, str]): :data:`GLYPHS` as a ``str.translate``
    table.
  _PH_OPEN (str): Private-use char that opens a protected-token
    placeholder.
  _PH_CLOSE (str): Private-use char that closes a placeholder.
  _PH_RE (re.Pattern[str]): Matches one placeholder.
  _FENCE_OPEN (re.Pattern[str]): Opening fence line (indent, marker, info).
  _BLANK_LINE (re.Pattern[str]): A line break followed by a blank line.
  _STRONG_STAR (re.Pattern[str]): ``**x**`` emphasis (never touching ``/``).
  _STRONG_UNDER (re.Pattern[str]): ``__x__`` emphasis candidates.
  _SEP_CELL (re.Pattern[str]): One table separator cell.
  _PIPE_SPLIT (re.Pattern[str]): Unescaped ``|``.
  _SPACE_RUN (re.Pattern[str]): Two or more spaces or tabs.
  _WORD (re.Pattern[str]): One alphanumeric token (for :func:`skeleton`).
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import ModuleType

CHECKOUT = Path(__file__).resolve().parents[2]
STAGED = CHECKOUT / "scripts" / "dev" / "claude-tree" / "dot-claude"
PRE_DIR = (
  CHECKOUT / "test_runs" / "claude-only-dev-install" / "reduction" / "pre"
)
VENDORED = frozenset({"unlazy", "awesome-code-cleanup"})
GLYPHS = {
  "\u2014": "-",
  "\u2013": "-",
  "\u2192": "->",
  "\u2190": "<-",
  "\u2265": ">=",
  "\u2264": "<=",
  "\u00d7": "x",
  "\u2026": "...",
  "\u2018": "'",
  "\u2019": "'",
  "\u201c": '"',
  "\u201d": '"',
  "\u00a0": " ",
}
_GLYPH_TABLE = str.maketrans(GLYPHS)
_PH_OPEN = "\ue000"
_PH_CLOSE = "\ue001"
_PH_RE = re.compile(f"{_PH_OPEN}(\\d+){_PH_CLOSE}")
_FENCE_OPEN = re.compile(r"^(\s*)(`{3,}|~{3,})(.*)$")
_BLANK_LINE = re.compile(r"\n[ \t]*\n")
_STRONG_STAR = re.compile(
  r"(?<![\w*/\\])\*\*(?=[^\s*/])((?:(?!\*\*|\n[ \t]*\n).)+?)"
  r"(?<=[^\s*/\\])\*\*(?![\w*/])",
  re.DOTALL,
)
_STRONG_UNDER = re.compile(
  r"(?<![\w\\])__(?=[^\s_])((?:(?!__|\n[ \t]*\n).)+?)"
  r"(?<=[^\s_\\])__(?!\w)",
  re.DOTALL,
)
_SEP_CELL = re.compile(r"^\s*:?-+:?\s*$")
_PIPE_SPLIT = re.compile(r"(?<!\\)\|")
_SPACE_RUN = re.compile(r"[ \t]{2,}")
_WORD = re.compile(r"[^\W_]+")


def segments(text: str) -> list[tuple[str, str]]:
  """Split Markdown into protected blocks and prose, line-preserving.

  Frontmatter is a leading ``---`` block; a fence runs from an opening
  backtick/tilde fence (any indent; a backtick fence's info string has no
  backtick) to a closing line of the same char at least as long, or to the
  end of the text. Concatenating the texts returns the input.

  Args:
    text (str): Markdown text.

  Returns:
    list[tuple[str, str]]: ``(kind, text)`` pairs; kind is
    ``frontmatter``, ``fence`` or ``prose``.

  Examples:
    >>> [k for k, _ in segments("---\\na: 1\\n---\\nx\\n```\\ny\\n```\\n")]
    ['frontmatter', 'prose', 'fence']
  """
  lines = text.splitlines(keepends=True)
  out: list[tuple[str, str]] = []
  i = 0
  if lines and lines[0].rstrip("\r\n") == "---":
    for j in range(1, len(lines)):
      if lines[j].rstrip() == "---":
        out.append(("frontmatter", "".join(lines[: j + 1])))
        i = j + 1
        break
  prose: list[str] = []
  while i < len(lines):
    m = _FENCE_OPEN.match(lines[i].rstrip("\r\n"))
    if m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
      if prose:
        out.append(("prose", "".join(prose)))
        prose = []
      marker = m.group(2)
      close = re.compile(rf"^\s*{re.escape(marker[0])}{{{len(marker)},}}\s*$")
      j = i + 1
      while j < len(lines) and not close.match(lines[j].rstrip("\r\n")):
        j += 1
      out.append(("fence", "".join(lines[i : j + 1])))
      i = j + 1
      continue
    prose.append(lines[i])
    i += 1
  if prose:
    out.append(("prose", "".join(prose)))
  return out


def _find_close(prose: str, start: int, run: int) -> int:
  """Find the closing backtick run of exactly ``run`` backticks.

  Args:
    prose (str): Prose text.
    start (int): Index just after the opening run.
    run (int): Opening run length.

  Returns:
    int: Index of the closing run, or ``-1`` when none precedes the next
    blank line (or the line end on a table row: GFM splits cells first,
    so a code span never crosses rows).

  Examples:
    >>> _find_close("`a``b`", 1, 1)
    5
    >>> _find_close("`a\\n\\nb`", 1, 1)
    -1
    >>> _find_close("| `a |\\n| b` |", 3, 1)
    -1
  """
  stop = _BLANK_LINE.search(prose, start)
  limit = stop.start() if stop else len(prose)
  line_start = prose.rfind("\n", 0, start) + 1
  if prose[line_start:start].lstrip(" \t").startswith("|"):
    eol = prose.find("\n", start)
    limit = min(limit, eol if eol >= 0 else len(prose))
  k = start
  while k < limit:
    if prose[k] != "`":
      k += 1
      continue
    m = k
    while m < len(prose) and prose[m] == "`":
      m += 1
    if m - k == run:
      return k
    k = m
  return -1


def protect(prose: str) -> tuple[str, list[str]]:
  """Replace inline code spans and HTML comments with placeholders.

  Code spans follow CommonMark: a run of n backticks (not escaped) closes
  at the next run of exactly n backticks within the same paragraph; an
  unmatched run is literal text. A comment runs from ``<!--`` to the next
  ``-->``.

  Args:
    prose (str): Prose text (no fences, no frontmatter).

  Returns:
    tuple[str, list[str]]: Text with placeholders, and the protected
    tokens in order.

  Raises:
    ValueError: When the text already holds a placeholder char.

  Examples:
    >>> protect("a `b` <!-- c --> d")[1]
    ['`b`', '<!-- c -->']
  """
  if _PH_OPEN in prose or _PH_CLOSE in prose:
    raise ValueError("text holds a private-use placeholder char")
  tokens: list[str] = []
  out: list[str] = []
  i, n = 0, len(prose)
  while i < n:
    end = -1
    if prose.startswith("<!--", i):
      close = prose.find("-->", i + 4)
      end = close + 3 if close >= 0 else -1
    elif prose[i] == "`" and not (i and prose[i - 1] == "\\"):
      j = i
      while j < n and prose[j] == "`":
        j += 1
      close = _find_close(prose, j, j - i)
      if close < 0:
        out.append(prose[i:j])
        i = j
        continue
      end = close + j - i
    if end < 0:
      out.append(prose[i])
      i += 1
      continue
    tokens.append(prose[i:end])
    out.append(f"{_PH_OPEN}{len(tokens) - 1}{_PH_CLOSE}")
    i = end
  return "".join(out), tokens


def single_backtick(token: str) -> str:
  """Rewrite a double-backtick code span as a single-backtick span.

  Args:
    token (str): Code span token, comment or other protected text.

  Returns:
    str: The single-backtick span when the token is a double-backtick
    span whose content (CommonMark strips one space on both sides first)
    is non-blank and has no backtick; the token unchanged otherwise.

  Examples:
    >>> single_backtick("``a b``")
    '`a b`'
    >>> single_backtick("`` `x` ``")
    '`` `x` ``'
  """
  if len(token) < 5 or token[:3] == "```" or token[-3:] == "```":
    return token
  if not (token.startswith("``") and token.endswith("``")):
    return token
  inner = token[2:-2]
  if len(inner) >= 2 and inner[0] == " " and inner[-1] == " ":
    inner = inner[1:-1]
  if "`" in inner or not inner.strip():
    return token
  return f"`{inner}`"


def restore(text: str, tokens: list[str], single: bool = False) -> str:
  """Put protected tokens back in place of their placeholders.

  Args:
    text (str): Text with placeholders from :func:`protect`.
    tokens (list[str]): Protected tokens.
    single (bool): When true, each token goes through
      :func:`single_backtick`.

  Returns:
    str: Text with every placeholder replaced.

  Examples:
    >>> t, toks = protect("x ``y`` z")
    >>> restore(t, toks, single=True)
    'x `y` z'
  """

  def put(m: re.Match[str]) -> str:
    """Return the token (possibly single-backticked) for one placeholder.

    Args:
      m (re.Match[str]): Placeholder match.

    Returns:
      str: Token text.

    Examples:
      >>> restore("\\ue0000\\ue001", ["`a`"])
      '`a`'
    """
    tok = tokens[int(m.group(1))]
    return single_backtick(tok) if single else tok

  return _PH_RE.sub(put, text)


def _unstrong_under(m: re.Match[str]) -> str:
  """Drop ``__`` markers only when the inner text holds whitespace.

  Args:
    m (re.Match[str]): :data:`_STRONG_UNDER` match.

  Returns:
    str: Inner text, or the match unchanged (identifiers like ``__init__``).

  Examples:
    >>> _STRONG_UNDER.sub(_unstrong_under, "__a b__ __init__")
    'a b __init__'
  """
  inner = m.group(1)
  return inner if re.search(r"\s", inner) else m.group(0)


def _table_cells(line: str) -> tuple[str, list[str], bool] | None:
  """Split a table row into indent, cells and trailing-pipe flag.

  Args:
    line (str): One line (placeholders in place of code spans).

  Returns:
    tuple[str, list[str], bool] | None: ``(indent, cells, closed)`` when
    the line starts with ``|``; ``None`` otherwise.

  Examples:
    >>> _table_cells("  | a |b|")
    ('  ', ['a', 'b'], True)
  """
  body = line.lstrip(" \t")
  if not body.startswith("|"):
    return None
  indent = line[: len(line) - len(body)]
  parts = _PIPE_SPLIT.split(body.rstrip())
  closed = len(parts) > 2 and parts[-1] == ""
  cells = parts[1:-1] if closed else parts[1:]
  return indent, [c.strip() for c in cells], closed


def _render_row(indent: str, cells: list[str], closed: bool) -> str:
  """Render a table row with one space around each cell.

  Args:
    indent (str): Leading indent.
    cells (list[str]): Stripped cell texts.
    closed (bool): Whether the row ends with ``|``.

  Returns:
    str: The row.

  Examples:
    >>> _render_row("", ["a", ""], True)
    '| a | |'
  """
  out = "|" + "|".join(f" {c} " if c else " " for c in cells)
  return indent + (out + "|" if closed else out.rstrip())


def _is_separator(cells: list[str]) -> bool:
  """Tell whether stripped cells form a table separator row.

  Args:
    cells (list[str]): Stripped cell texts.

  Returns:
    bool: True when every cell is ``---`` style (optional colons).

  Examples:
    >>> _is_separator(["---", ":-:"]), _is_separator(["-", "a"])
    (True, False)
  """
  return bool(cells) and all(_SEP_CELL.match(c) for c in cells)


def _tables(lines: list[str]) -> list[str]:
  """Collapse padding in every Markdown table of a prose line list.

  A table is a run of lines starting with ``|`` whose second line is a
  separator row.

  Args:
    lines (list[str]): Prose lines (placeholders in place of code).

  Returns:
    list[str]: Lines with table rows re-rendered.

  Examples:
    >>> _tables(["|  a  | b |", "|:---|---:|", "| 1   |  2|"])
    ['| a | b |', '| --- | --- |', '| 1 | 2 |']
  """
  out = list(lines)
  i = 0
  while i < len(out):
    first = _table_cells(out[i])
    sep = _table_cells(out[i + 1]) if i + 1 < len(out) else None
    if not (first and sep and _is_separator(sep[1])):
      i += 1
      continue
    j = i
    while j < len(out) and (row := _table_cells(out[j])) is not None:
      indent, cells, closed = row
      if j == i + 1:
        cells = ["---"] * len(cells)
      out[j] = _render_row(
        indent, [_SPACE_RUN.sub(" ", c) for c in cells], closed
      )
      j += 1
    i = j
  return out


def _reduce_prose(prose: str) -> str:
  """Apply every presentation transform to one prose segment.

  Args:
    prose (str): Prose text (no fences, no frontmatter).

  Returns:
    str: Reduced prose.

  Examples:
    >>> _reduce_prose("**A** \\u2014 `**b**`  \\n\\n\\n")
    'A - `**b**`\\n\\n'
  """
  text, tokens = protect(prose)
  text = text.translate(_GLYPH_TABLE)
  text = _STRONG_STAR.sub(r"\1", text)
  text = _STRONG_UNDER.sub(_unstrong_under, text)
  ends_nl = text.endswith("\n")
  lines = [ln.rstrip() for ln in text.split("\n")]
  if ends_nl:
    lines.pop()
  kept: list[str] = []
  for ln in _tables(lines):
    if not (ln == "" and kept and kept[-1] == ""):
      kept.append(ln)
  out = "\n".join(kept) + ("\n" if ends_nl else "")
  return restore(out, tokens, single=True)


def reduce(text: str) -> str:
  """Reduce Markdown tokens without changing any word (idempotent).

  Args:
    text (str): Markdown text (rule or skill file, or a fragment).

  Returns:
    str: Reduced text; frontmatter, fences, code spans and comments are
    byte-identical except that a double-backtick span may lose a backtick
    pair.

  Raises:
    ValueError: When the text holds a private-use placeholder char.

  Examples:
    >>> got = reduce("**Must** read \\u2192 `a\\u2014**b**`\\n")
    >>> got == "Must read -> `a\\u2014**b**`\\n"
    True
    >>> reduce("glob docs/** and **/x stay\\n")
    'glob docs/** and **/x stay\\n'
  """
  parts: list[str] = []
  prev_blank = False
  for kind, seg in segments(text):
    if kind != "prose":
      parts.append(seg)
      prev_blank = False
      continue
    red = _reduce_prose(seg)
    if prev_blank:
      red = red.lstrip("\n")
    parts.append(red)
    prev_blank = red.endswith("\n\n") or red == "\n"
  return "".join(parts)


def _canon_prose(prose: str) -> str:
  """Erase table separator and pipe-spacing differences in prose lines.

  Works on fragments (a single table row) as well as whole tables.

  Args:
    prose (str): Reduced prose.

  Returns:
    str: Prose with table rows in a padding-free form.

  Examples:
    >>> _canon_prose("|a| b |\\n|:--|---|\\n")
    '|a|b|\\n|---|---|\\n'
  """
  text, tokens = protect(prose)
  lines = text.split("\n")
  for k, ln in enumerate(lines):
    row = _table_cells(ln)
    if row is None:
      continue
    _, cells, closed = row
    if _is_separator(cells):
      cells = ["---"] * len(cells)
    lines[k] = "|" + "|".join(cells) + ("|" if closed else "")
  return restore("\n".join(lines), tokens)


def canonical(text: str) -> str:
  """Normal form that erases exactly the :func:`reduce` differences.

  ``canonical(t) == canonical(reduce(t))`` for every text, because
  :func:`reduce` is idempotent; changing a word, digit, path or code span
  changes the result.

  Args:
    text (str): Markdown text or fragment.

  Returns:
    str: Reduced text with table padding erased and every whitespace run
    collapsed to one space.

  Examples:
    >>> canonical("**A**  \\u2014 b\\n\\n\\n") == canonical("A - b")
    True
    >>> canonical("A - b") == canonical("A - c")
    False
  """
  parts = [
    seg if kind != "prose" else _canon_prose(seg)
    for kind, seg in segments(reduce(text))
  ]
  return " ".join("".join(parts).split())


def skeleton(text: str) -> tuple[list[str], list[str]]:
  """Independent witness: word tokens and code contents of a text.

  Args:
    text (str): Markdown text.

  Returns:
    tuple[list[str], list[str]]: Alphanumeric tokens of the whole text
    (the multiplication sign read as ``x``), and the code contents (fence
    segments and code spans in single-backtick form) in order.

  Examples:
    >>> skeleton("**a1** ``b``\\n")
    (['a1', 'b'], ['`b`'])
  """
  words = _WORD.findall(text.replace("\u00d7", "x"))
  code: list[str] = []
  for kind, seg in segments(text):
    if kind == "fence":
      code.append(seg)
    elif kind == "prose":
      code += [single_backtick(t) for t in protect(seg)[1]]
  return words, code


def equivalent(source: str, reduced: str) -> bool:
  """Tell whether two texts differ only by :func:`reduce` transforms.

  Args:
    source (str): Original text.
    reduced (str): Candidate reduced text.

  Returns:
    bool: True when canonical forms and skeletons both match.

  Examples:
    >>> equivalent("**a** \\u2014 b", "a - b"), equivalent("a b", "a c")
    (True, False)
  """
  same_words = skeleton(source) == skeleton(reduced)
  return same_words and canonical(source) == canonical(reduced)


def _load_converter() -> ModuleType:
  """Import ``convert_cursor_rules.py`` from this script's directory.

  Returns:
    ModuleType: The converter module (reused when already imported).

  Examples:
    >>> _load_converter().CONTAINER
    'container'
  """
  if "convert_cursor_rules" in sys.modules:
    return sys.modules["convert_cursor_rules"]
  path = Path(__file__).resolve().parent / "convert_cursor_rules.py"
  spec = importlib.util.spec_from_file_location("convert_cursor_rules", path)
  mod = importlib.util.module_from_spec(spec)
  sys.modules["convert_cursor_rules"] = mod
  spec.loader.exec_module(mod)
  return mod


def staged_files(staged: Path = STAGED) -> list[str]:
  """List staged rule and skill Markdown files (vendored skills left out).

  Args:
    staged (Path): Staged ``.claude`` directory.

  Returns:
    list[str]: Sorted paths relative to ``staged``.

  Examples:
    >>> "rules/workspace-guardrails.md" in staged_files()
    True
  """
  out = []
  for top in ("rules", "skills"):
    for p in (staged / top).rglob("*.md"):
      rel = p.relative_to(staged)
      if top == "skills" and rel.parts[1] in VENDORED:
        continue
      out.append(str(rel))
  return sorted(out)


def verify_tree(staged: Path = STAGED, pre_dir: Path = PRE_DIR) -> int:
  """Prove every staged file is a reduction of its source; print sizes.

  Untriaged converter outputs are compared with a fresh unreduced
  conversion; triaged and hand-made files with their pre-reduction copy.
  A file must also be fully reduced (``reduce(f) == f``).

  Args:
    staged (Path): Staged ``.claude`` directory.
    pre_dir (Path): Directory of pre-reduction copies.

  Returns:
    int: 0 when every file is equivalent and reduced, 1 otherwise.

  Examples:
    >>> # ../.venv/bin/python3 scripts/dev/semantic_reduce.py --verify-tree
    >>> verify_tree()  # doctest: +SKIP
    0
  """
  ccr = _load_converter()
  triaged = ccr.triaged_outputs(ccr.CHECKOUT)
  bad = total_before = total_after = 0
  with tempfile.TemporaryDirectory() as tmp:
    fresh = Path(tmp)
    ccr.write_tree(ccr.convert(ccr.CHECKOUT), fresh, reduced=False)
    for rel in staged_files(staged):
      cur = (staged / rel).read_text(encoding="utf-8")
      origin, src_path = "pre", pre_dir / rel
      if rel not in triaged and (fresh / rel).is_file():
        origin, src_path = "converter", fresh / rel
      if not src_path.is_file():
        print(f"FAIL {rel}: no {origin} source")
        bad += 1
        continue
      src = src_path.read_text(encoding="utf-8")
      before, after = len(src.encode()), len(cur.encode())
      total_before += before
      total_after += after
      status = "ok"
      if not equivalent(src, cur):
        status = "FAIL not-equivalent"
      elif reduce(cur) != cur:
        status = "FAIL not-reduced"
      bad += status != "ok"
      print(f"{status} {origin} {rel} {before} -> {after}")
  saved = total_before - total_after
  print(f"TOTAL {total_before} -> {total_after} bytes (saved {saved})")
  return 1 if bad else 0


def apply(
  paths: list[Path], staged: Path = STAGED, pre_dir: Path = PRE_DIR
) -> int:
  """Save a pre-reduction copy of each file once, then reduce it in place.

  An existing pre-copy is kept, so a rerun never overwrites the original.

  Args:
    paths (list[Path]): Files under ``staged``.
    staged (Path): Staged ``.claude`` directory.
    pre_dir (Path): Directory of pre-reduction copies.

  Returns:
    int: Number of files whose text changed.

  Examples:
    >>> d = Path(tempfile.mkdtemp())
    >>> (d / "s").mkdir()
    >>> _ = (d / "s" / "a.md").write_text("**x**\\n")
    >>> apply([d / "s" / "a.md"], d / "s", d / "pre")
    1
    >>> (d / "pre" / "a.md").read_text(), (d / "s" / "a.md").read_text()
    ('**x**\\n', 'x\\n')
  """
  changed = 0
  for path in paths:
    pre = pre_dir / path.resolve().relative_to(staged.resolve())
    if not pre.is_file():
      pre.parent.mkdir(parents=True, exist_ok=True)
      shutil.copyfile(path, pre)
    text = path.read_text(encoding="utf-8")
    new = reduce(text)
    if new != text:
      path.write_text(new, encoding="utf-8")
      changed += 1
  return changed


def main(argv: list[str] | None = None) -> int:
  """Run the CLI: ``--verify-tree`` or ``--apply FILE...``.

  Args:
    argv (list[str] | None): CLI arguments; ``None`` reads ``sys.argv``.

  Returns:
    int: Process exit code (2 when no action was given).

  Examples:
    >>> # ../.venv/bin/python3 scripts/dev/semantic_reduce.py --verify-tree
    >>> main(["--verify-tree"])  # doctest: +SKIP
    0
  """
  ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  ap.add_argument("--verify-tree", action="store_true")
  ap.add_argument("--apply", nargs="+", type=Path, metavar="FILE")
  args = ap.parse_args(argv)
  if args.apply:
    n = apply(args.apply)
    print(f"reduced {n} of {len(args.apply)} file(s); pre-copies: {PRE_DIR}")
    return 0
  if args.verify_tree:
    return verify_tree()
  ap.print_help()
  return 2


if __name__ == "__main__":
  raise SystemExit(main())

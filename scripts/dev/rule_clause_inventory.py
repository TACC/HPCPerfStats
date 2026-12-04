#!/usr/bin/env python3
"""Split the Cursor rule sources into clause units for the migration map.

Rule-migration tooling for the move from Cursor to Claude Code: every rule
source is split into units (bullet item, numbered item, table row, fenced
code block, paragraph, frontmatter key, hook message). Each unit gets an id
``<source>:<sha8 of whitespace-normalized text>`` (``#2``, ``#3`` ... on a
repeat of the same text within one source, in document order) and an
automatic kind guess (``kind_auto``) that the operator reviews later.

Outputs under ``docs/history/``:

* ``cursor-rule-migration-map.tsv``: one row per unit. ``kind``,
  ``destination`` and ``dest_ref`` are review columns: ``--write`` keeps
  them for every id whose text is unchanged and resets them otherwise.
* ``cursor-rule-migration-sources.tsv``: sha256, size, line and unit count
  of each source (the rule freeze: a changed source goes through the map).
* ``cursor-rule-migration-enforcement-parity.tsv``: every public top-level
  function of ``cursor-hooks/hpc_hook_lib.py`` and
  ``cursor-hooks/hpc_claude_hooks.py`` plus each ``cursor-hooks/check-*.py``
  ``main`` (review columns kept the same way).
* Review ledgers (rewordings, rule questions, scope changes): ``--write``
  creates them when missing and never rewrites them.

Hook-message criterion (``hook-message`` units): every string literal in the
two hook modules, f-strings rendered with ``{expr}`` placeholders and
implicit concatenations merged (the parser already joins them), that is not
a docstring, is not inside a ``re.*`` call, is at least
``HOOK_MESSAGE_MIN_CHARS`` characters long and has at least
``HOOK_MESSAGE_MIN_WORDS`` whitespace-separated words. This also catches
messages built in helpers and module constants, at the cost of a few
prose-like literals that never reach the agent (triage marks those).
A message assembled with ``+`` from several literals yields one unit per
literal.

Markdown splitting rules: a fenced block (with its fences) is one unit; a
bullet or numbered item at any depth is one unit with its continuation
lines (nested items are their own units); table header and separator rows
are skipped, every other table row is a unit; consecutive other lines form
a paragraph unit (blockquotes included); each top-level frontmatter key is
a unit; headings and thematic breaks are not units, the nearest heading is
recorded in the ``heading`` column.

CLI::

  ../.venv/bin/python3 scripts/dev/rule_clause_inventory.py --write
  ../.venv/bin/python3 scripts/dev/rule_clause_inventory.py --check

Attributes:
  CHECKOUT: Git checkout root (two levels above this file).
  WORKSPACE: Workspace root holding ``CLAUDE.md`` (parent of ``CHECKOUT``).
  WS_PREFIX: Source-name prefix for workspace-relative sources.
  HISTORY_DIR: Checkout-relative directory of the TSV outputs.
  MAP_NAME: File name of the clause map TSV.
  SOURCES_NAME: File name of the source freeze TSV.
  PARITY_NAME: File name of the enforcement parity TSV.
  REWORDINGS_NAME: File name of the rewordings ledger TSV.
  QUESTIONS_NAME: File name of the rule questions ledger TSV.
  SCOPE_CHANGES_NAME: File name of the scope changes ledger TSV.
  MAP_HEADER: Column names of the clause map.
  SOURCES_HEADER: Column names of the source freeze.
  PARITY_HEADER: Column names of the enforcement parity list.
  REWORDINGS_HEADER: Column names of the rewordings ledger.
  QUESTIONS_HEADER: Column names of the rule questions ledger.
  SCOPE_CHANGES_HEADER: Column names of the scope changes ledger.
  SCOPE_CHANGES_SEED: Initial scope-change rows (not yet approved).
  LEDGERS: ``(file name, header, seed rows)`` of each review ledger.
  REVIEW_DEFAULTS: Map review columns and their untriaged values.
  PARITY_REVIEW_COLUMNS: Parity columns kept across ``--write``.
  PENDING: Placeholder for review columns not yet triaged.
  RULE_TREES: Checkout-relative directories whose ``*.mdc`` are sources.
  EXTRA_MARKDOWN_SOURCES: Further Markdown sources (``ws:`` = workspace).
  HOOK_MESSAGE_SOURCES: Python hook modules scanned for message literals.
  PARITY_CHECK_GLOB: Glob (under ``cursor-hooks/``) of check scripts.
  HOOK_MESSAGE_MIN_CHARS: Minimum length of a hook-message literal.
  HOOK_MESSAGE_MIN_WORDS: Minimum word count of a hook-message literal.
  EXCERPT_MAX: Maximum excerpt length in the map.
  KIND_VALUES: Every value ``kind_auto`` can take.
  LIST_BLOCKS: Block types that take indented continuation lines.
  _FENCE_RE: Opening line of a fenced code block.
  _ATX_RE: ATX heading line.
  _HR_RE: Thematic break line.
  _BULLET_RE: Bullet list item line.
  _NUMBERED_RE: Numbered list item line.
  _TABLE_SEP_RE: Table separator row.
  _FM_KEY_RE: Top-level YAML key line in frontmatter.
  _PLUMBING_RE: Text that names Cursor-only plumbing.
  _DATE_RE: ISO date of the 2000s.
  _SHA_RE: Hex word that looks like a commit sha.
  _PAST_RE: Past-tense marker words.
  _EXAMPLE_LEAD_RE: Text that opens as an example.
  _ITEM_MARK_RE: Leading list, table or bold marker of a unit.
  _ANTI_LEAD_RE: Unit body that opens as an anti-pattern.
  _ANTI_RE: Table header or heading that marks anti-patterns.
  _LAW_CASED_RE: Upper-case law markers (case-sensitive).
  _LAW_WORDS_RE: Law marker words (case-insensitive).
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import io
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

CHECKOUT = Path(__file__).resolve().parents[2]
WORKSPACE = CHECKOUT.parent
WS_PREFIX = "ws:"
HISTORY_DIR = "docs/history"
MAP_NAME = "cursor-rule-migration-map.tsv"
SOURCES_NAME = "cursor-rule-migration-sources.tsv"
PARITY_NAME = "cursor-rule-migration-enforcement-parity.tsv"
REWORDINGS_NAME = "cursor-rule-migration-rewordings.tsv"
QUESTIONS_NAME = "cursor-rule-migration-rule-questions.tsv"
SCOPE_CHANGES_NAME = "cursor-rule-migration-scope-changes.tsv"
MAP_HEADER = (
  "unit_id",
  "source",
  "heading",
  "kind_auto",
  "kind",
  "destination",
  "dest_ref",
  "text_sha256",
  "excerpt",
)
SOURCES_HEADER = ("source", "sha256", "bytes", "lines", "units")
PARITY_HEADER = ("function", "module", "new_home", "test", "status")
REWORDINGS_HEADER = ("unit_id", "old", "new", "reason")
QUESTIONS_HEADER = ("unit_ids", "question", "answer", "answered_by", "date")
SCOPE_CHANGES_HEADER = (
  "change",
  "before",
  "after",
  "reason",
  "approved_by",
  "date",
)
SCOPE_CHANGES_SEED = (
  (
    "read-proof-epoch",
    "Read-before-edit and close-time rule checks count a rule as read only"
    " if it was Read this turn (since the last user prompt);"
    " agent-discipline-core pre-close row 5, domain_rule_read_issues",
    "the gate counts a rule as loaded for the current ledger epoch"
    " (Read or auto-loaded since the last epoch row)",
    "Claude loads path rules on file access and keeps them in context;"
    " the session ledger epoch replaces the per-turn transcript scan"
    " (plan claude-only-dev-install L-b, D12)",
    "",
    "2026-12-03",
  ),
  (
    "drop-createplan-checks",
    "three Cursor hook checks on the CreatePlan tool:"
    " check-create-plan-disk-sync.py, check-pre-create-plan-reads.py,"
    " check-block-until-plan-disk.py",
    "dropped; 'disk is authority' stays in the plan rules and the"
    " plan-write hook",
    "CreatePlan is a Cursor-only tool; Claude Code has no equivalent"
    " (plan claude-only-dev-install L-b, L-d)",
    "",
    "2026-12-03",
  ),
)
LEDGERS = (
  (REWORDINGS_NAME, REWORDINGS_HEADER, ()),
  (QUESTIONS_NAME, QUESTIONS_HEADER, ()),
  (SCOPE_CHANGES_NAME, SCOPE_CHANGES_HEADER, SCOPE_CHANGES_SEED),
)
PENDING = "pending"
REVIEW_DEFAULTS = (
  ("kind", PENDING),
  ("destination", PENDING),
  ("dest_ref", ""),
)
PARITY_REVIEW_COLUMNS = ("new_home", "test", "status")
RULE_TREES = ("hpcperfstats/cursor-rules", "monitor/cursor-rules")
EXTRA_MARKDOWN_SOURCES = (
  "hpcperfstats/cursor-rules/RULES_README.md",
  "monitor/cursor-rules/RULES_README.md",
  "docs/plans/PLAN_TEMPLATE.md",
  "ws:CLAUDE.md",
  "ws:.claude/cursor-agent-requested.md",
)
HOOK_MESSAGE_SOURCES = (
  "cursor-hooks/hpc_claude_hooks.py",
  "cursor-hooks/hpc_hook_lib.py",
)
PARITY_CHECK_GLOB = "check-*.py"
HOOK_MESSAGE_MIN_CHARS = 40
HOOK_MESSAGE_MIN_WORDS = 5
EXCERPT_MAX = 120
KIND_VALUES = (
  "cursor-plumbing",
  "narrative",
  "example",
  "anti-pattern",
  "law",
  "procedure",
  "contract",
)
LIST_BLOCKS = ("bullet", "numbered")

_FENCE_RE = re.compile(r"^(\s*)(`{3,}|~{3,})")
_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR_RE = re.compile(
  r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_BULLET_RE = re.compile(r"^(\s*)[-*+][ \t]+\S")
_NUMBERED_RE = re.compile(r"^(\s*)\d{1,9}[.)][ \t]+\S")
_TABLE_SEP_RE = re.compile(
  r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$"
)
_FM_KEY_RE = re.compile(r"^[A-Za-z_][\w-]*\s*:")
_PLUMBING_RE = re.compile(
  r"CreatePlan|Plan UI|hooks\.json|dual[- ]regist|workspace-profile"
  r"|\.cursor/|cursor-hooks/|Cursor Settings",
  re.I,
)
_DATE_RE = re.compile(r"\b20\d\d-\d\d-\d\d\b")
_SHA_RE = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
_PAST_RE = re.compile(
  r"\b(?:was|were|had|did|broke|caused|happened|ran|went|lost|[a-z]{3,}ed)\b",
  re.I,
)
_EXAMPLE_LEAD_RE = re.compile(
  r"^(?:[-*+]\s+|\d+[.)]\s+|>\s*)?(?:\*\*)?(?:e\.g\.|for example|examples?\b)",
  re.I,
)
_ITEM_MARK_RE = re.compile(r"^(?:[-*+]|\d+[.)]|\|)?\s*(?:\*\*)?")
_ANTI_LEAD_RE = re.compile(r"don'?t\b|anti-?pattern", re.I)
_ANTI_RE = re.compile(r"\bdon'?t\b|anti-?pattern", re.I)
_LAW_CASED_RE = re.compile(r"\b(?:MUST|NEVER|LAW)\b")
_LAW_WORDS_RE = re.compile(
  r"\b(?:non-negotiable|forbidden|do not|must not|never|mandatory)\b",
  re.I,
)


class Block(NamedTuple):
  """One raw unit as the splitter sees it, before ids are assigned.

  Attributes:
    block: Block type (``frontmatter``, ``bullet``, ``numbered``,
      ``table-row``, ``code``, ``paragraph`` or ``hook-message``).
    text: Unit text as it appears in the source (fences included).
    heading: Nearest heading, frontmatter marker or enclosing def name.
    line: 1-based source line where the unit starts.
    context: Table header row for ``table-row`` units, else empty.
  """

  block: str
  text: str
  heading: str
  line: int
  context: str = ""


class Unit(NamedTuple):
  """A clause unit with its id, ready for the map.

  Attributes:
    unit_id: ``<source>:<sha8>`` plus ``#n`` on repeats within the source.
    source: Source name (checkout-relative, or ``ws:`` + workspace-relative).
    heading: Nearest heading or enclosing scope.
    kind_auto: Heuristic kind (one of ``KIND_VALUES``).
    text_sha256: sha256 of the whitespace-normalized text.
    excerpt: Escaped excerpt of the normalized text.
    block: Block type the splitter assigned.
    line: 1-based line of the unit in its source.
  """

  unit_id: str
  source: str
  heading: str
  kind_auto: str
  text_sha256: str
  excerpt: str
  block: str
  line: int


class Inventory(NamedTuple):
  """Units and freeze rows of every present source.

  Attributes:
    units: All units, ordered by source then position.
    sources: Freeze rows ``(source, sha256, bytes, lines, units)``.
    missing: Declared sources whose file does not exist.
  """

  units: list[Unit]
  sources: list[tuple[str, str, int, int, int]]
  missing: list[str]


def normalize(text: str) -> str:
  """Collapse every whitespace run to one space and strip the ends.

  Args:
    text (str): Raw unit text.

  Returns:
    str: Whitespace-normalized text (the hashed form).

  Examples:
    >>> normalize("  a\\n\\t b  ")
    'a b'
  """
  return " ".join(text.split())


def sha256_text(text: str) -> str:
  """Hash UTF-8 text with sha256.

  Args:
    text (str): Text to hash.

  Returns:
    str: Lower-case hex digest.

  Examples:
    >>> sha256_text("a")[:8]
    'ca978112'
  """
  return hashlib.sha256(text.encode("utf-8")).hexdigest()


def excerpt(text: str, limit: int = EXCERPT_MAX) -> str:
  """Make a one-line excerpt with tabs, newlines and backslashes escaped.

  Args:
    text (str): Unit text (normally already normalized).
    limit (int): Maximum excerpt length; longer text ends in ``...``.

  Returns:
    str: Escaped excerpt of at most ``limit`` characters.

  Examples:
    >>> excerpt("a\\tb")
    'a\\\\tb'
    >>> len(excerpt("x" * 300))
    120
  """
  esc = (
    text.replace("\\", "\\\\")
    .replace("\t", "\\t")
    .replace("\r", "\\r")
    .replace("\n", "\\n")
  )
  if len(esc) <= limit:
    return esc
  return esc[: limit - 3] + "..."


def _split_frontmatter(lines: list[str]) -> tuple[list[Block], int]:
  """Split a leading ``---`` YAML block into one unit per top-level key.

  Args:
    lines (list[str]): Source lines without line endings.

  Returns:
    tuple[list[Block], int]: Frontmatter units and the index of the first
    body line (0 when there is no closed frontmatter block).

  Examples:
    >>> blocks, start = _split_frontmatter(["---", "a: 1", "---", "x"])
    >>> (blocks[0].text, start)
    ('a: 1', 3)
  """
  if not lines or lines[0].strip() != "---":
    return [], 0
  end = next(
    (k for k in range(1, len(lines)) if lines[k].strip() == "---"), None
  )
  if end is None:
    return [], 0
  groups: list[tuple[int, list[str]]] = []
  for k in range(1, end):
    if _FM_KEY_RE.match(lines[k]) or not groups:
      if lines[k].strip():
        groups.append((k + 1, [lines[k]]))
    elif lines[k].strip():
      groups[-1][1].append(lines[k])
  blocks = [
    Block("frontmatter", "\n".join(body), "(frontmatter)", line)
    for line, body in groups
  ]
  return blocks, end + 1


def _emit(blocks: list[Block], cur: dict | None, heading: str) -> None:
  """Append the open block to ``blocks`` when it has text.

  Args:
    blocks (list[Block]): Output list, appended in place.
    cur (dict | None): Open block state with keys ``block``, ``lines`` and
      ``line`` (list items also carry ``indent`` and ``blank``), or None.
    heading (str): Heading recorded on the block.

  Returns:
    None

  Examples:
    >>> out = []
    >>> _emit(out, {"block": "paragraph", "lines": ["x"], "line": 1}, "H")
    >>> out[0].text, out[0].heading
    ('x', 'H')
  """
  if cur is None:
    return
  body = "\n".join(cur["lines"]).rstrip()
  if body.strip():
    blocks.append(Block(cur["block"], body, heading, cur["line"]))


def _fence_end(lines: list[str], start: int, marker: str) -> int:
  """Find the closing fence line of a fenced code block.

  Args:
    lines (list[str]): Source lines.
    start (int): Index of the opening fence line.
    marker (str): Opening fence run (three or more backticks or tildes).

  Returns:
    int: Index of the closing fence, or the last line when unclosed.

  Examples:
    >>> _fence_end(["```", "# x", "", "```", "y"], 0, "```")
    3
  """
  close_re = re.compile(
    r"^\s*" + re.escape(marker[0]) + "{" + str(len(marker)) + r",}\s*$"
  )
  for j in range(start + 1, len(lines)):
    if close_re.match(lines[j]):
      return j
  return len(lines) - 1


def split_markdown(text: str) -> list[Block]:
  """Split Markdown (``.mdc`` / ``.md``) text into clause blocks.

  See the module docstring for the unit rules. Headings set the ``heading``
  column of the units below them and are not units themselves.

  Args:
    text (str): Whole source text.

  Returns:
    list[Block]: Blocks in document order.

  Examples:
    >>> [b.block for b in split_markdown("# T\\n\\n- a\\n- b\\n\\npara")]
    ['bullet', 'bullet', 'paragraph']
  """
  lines = text.splitlines()
  blocks, i = _split_frontmatter(lines)
  heading = ""
  cur: dict | None = None
  table_header: str | None = None
  while i < len(lines):
    line = lines[i]
    stripped = line.strip()
    fence = _FENCE_RE.match(line)
    atx = _ATX_RE.match(line)
    item = _BULLET_RE.match(line) or _NUMBERED_RE.match(line)
    if stripped.startswith("|") and not fence:
      _emit(blocks, cur, heading)
      cur = None
      if table_header is None:
        table_header = stripped
      elif not _TABLE_SEP_RE.match(stripped):
        blocks.append(
          Block("table-row", stripped, heading, i + 1, table_header)
        )
      i += 1
      continue
    table_header = None
    if not stripped:
      if cur is not None and cur["block"] in LIST_BLOCKS:
        cur["blank"] = True
      else:
        _emit(blocks, cur, heading)
        cur = None
    elif fence or atx or _HR_RE.match(line) or item:
      _emit(blocks, cur, heading)
      cur = None
      if fence:
        end = _fence_end(lines, i, fence.group(2))
        blocks.append(
          Block("code", "\n".join(lines[i : end + 1]), heading, i + 1)
        )
        i = end
      elif atx:
        heading = normalize((atx.group(2) or "").replace("*", ""))
      elif item:
        cur = {
          "block": "bullet" if _BULLET_RE.match(line) else "numbered",
          "lines": [line],
          "line": i + 1,
          "indent": len(item.group(1).expandtabs(2)),
          "blank": False,
        }
    elif (
      cur is not None
      and cur["block"] in LIST_BLOCKS
      and (
        not cur["blank"] or len(line) - len(line.lstrip()) >= cur["indent"] + 2
      )
    ):
      cur["lines"].extend(["", line] if cur["blank"] else [line])
      cur["blank"] = False
    elif cur is not None and cur["block"] == "paragraph":
      cur["lines"].append(line)
    else:
      _emit(blocks, cur, heading)
      cur = {"block": "paragraph", "lines": [line], "line": i + 1}
    i += 1
  _emit(blocks, cur, heading)
  return blocks


def _render_fstring(node: ast.JoinedStr) -> str:
  """Render an f-string as its literal text with ``{expr}`` placeholders.

  Args:
    node (ast.JoinedStr): Parsed f-string.

  Returns:
    str: Literal parts joined with each replacement field as ``{expr}``.

  Examples:
    >>> _render_fstring(ast.parse('f"a {b} c"').body[0].value)
    'a {b} c'
  """
  out: list[str] = []
  for part in node.values:
    if isinstance(part, ast.Constant) and isinstance(part.value, str):
      out.append(part.value)
    elif isinstance(part, ast.FormattedValue):
      out.append("{" + ast.unparse(part.value) + "}")
  return "".join(out)


def _is_re_call(node: ast.AST) -> bool:
  """Tell whether a node is a call to a ``re`` module function.

  Args:
    node (ast.AST): Any AST node.

  Returns:
    bool: True for ``re.<name>(...)`` calls.

  Examples:
    >>> _is_re_call(ast.parse("re.compile('x')").body[0].value)
    True
  """
  return (
    isinstance(node, ast.Call)
    and isinstance(node.func, ast.Attribute)
    and isinstance(node.func.value, ast.Name)
    and node.func.value.id == "re"
  )


def is_hook_message(text: str) -> bool:
  """Apply the length and word-count part of the hook-message criterion.

  Args:
    text (str): Literal text (f-string placeholders included).

  Returns:
    bool: True when the text is long and wordy enough to be a message.

  Examples:
    >>> is_hook_message("Read every triggered rule before the first edit.")
    True
    >>> is_hook_message("^##\\\\s*Agent rule dispatch")
    False
  """
  return (
    len(text) >= HOOK_MESSAGE_MIN_CHARS
    and len(text.split()) >= HOOK_MESSAGE_MIN_WORDS
  )


def _excluded_literals(tree: ast.Module) -> set[int]:
  """Collect ids of string nodes that never count as hook messages.

  Docstrings, everything inside a ``re.*`` call, and the literal pieces of
  an f-string (the whole f-string is judged instead).

  Args:
    tree (ast.Module): Parsed hook module.

  Returns:
    set[int]: ``id()`` values of the excluded nodes.

  Examples:
    >>> tree = ast.parse('"doc"\\nx = "kept"')
    >>> [id(n.value) in _excluded_literals(tree) for n in tree.body]
    [True, False]
  """
  skip: set[int] = set()
  scopes = ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
  for node in ast.walk(tree):
    if isinstance(node, scopes) and node.body:
      first = node.body[0]
      if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        skip.add(id(first.value))
    if _is_re_call(node):
      skip.update(id(sub) for sub in ast.walk(node))
    if isinstance(node, ast.JoinedStr):
      skip.update(id(part) for part in node.values)
  return skip


def _scope_of(child: ast.AST, scope: str) -> str:
  """Name the heading scope for a child node.

  Args:
    child (ast.AST): Child node being entered.
    scope (str): Scope of the parent (``<module>`` at top level).

  Returns:
    str: Dotted def/class name, the assigned module-level name, or
    ``scope`` unchanged.

  Examples:
    >>> _scope_of(ast.parse("X = 'a'").body[0], "<module>")
    'X'
  """
  if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
    return child.name if scope == "<module>" else f"{scope}.{child.name}"
  if scope == "<module>":
    target = None
    if isinstance(child, ast.Assign):
      target = child.targets[0]
    elif isinstance(child, ast.AnnAssign):
      target = child.target
    if isinstance(target, ast.Name):
      return target.id
  return scope


def split_python_messages(text: str) -> list[Block]:
  """Extract agent-facing message literals from a hook module.

  Applies the hook-message criterion of the module docstring. The heading
  is the dotted name of the enclosing def/class, the assigned module-level
  name, or ``<module>``.

  Args:
    text (str): Python source text.

  Returns:
    list[Block]: ``hook-message`` blocks ordered by position.

  Raises:
    SyntaxError: When the source does not parse.

  Examples:
    >>> src = 'def f():\\n  return "Read every rule named here before editing."'
    >>> [(b.heading, b.line) for b in split_python_messages(src)]
    [('f', 2)]
  """
  tree = ast.parse(text)
  skip = _excluded_literals(tree)
  found: list[tuple[int, int, str, str]] = []
  stack: list[tuple[ast.AST, str]] = [(tree, "<module>")]
  while stack:
    node, scope = stack.pop()
    for child in ast.iter_child_nodes(node):
      child_scope = _scope_of(child, scope)
      literal = None
      if id(child) in skip:
        pass
      elif isinstance(child, ast.Constant) and isinstance(child.value, str):
        literal = child.value
      elif isinstance(child, ast.JoinedStr):
        literal = _render_fstring(child)
      if literal is not None and is_hook_message(literal):
        found.append((child.lineno, child.col_offset, child_scope, literal))
      stack.append((child, child_scope))
  found.sort(key=lambda row: (row[0], row[1]))
  return [Block("hook-message", lit, sc, ln) for ln, _c, sc, lit in found]


def kind_auto(
  block: str, text: str, heading: str = "", context: str = ""
) -> str:
  """Guess a unit's kind; the operator reviews every guess later.

  First match wins: ``cursor-plumbing`` (``_PLUMBING_RE``); ``narrative``
  (``_DATE_RE``, or ``_SHA_RE`` plus ``_PAST_RE``); ``example`` (fenced
  code or ``_EXAMPLE_LEAD_RE``); ``anti-pattern`` (table row under an
  ``_ANTI_RE`` header, ``_ANTI_LEAD_RE`` body, or an anti-pattern
  heading); ``law`` (``_LAW_CASED_RE`` or ``_LAW_WORDS_RE``);
  ``procedure`` (numbered item); otherwise ``contract``.

  Args:
    block (str): Block type from the splitter.
    text (str): Unit text.
    heading (str): Nearest heading.
    context (str): Table header row for table rows.

  Returns:
    str: One of ``KIND_VALUES``.

  Examples:
    >>> kind_auto("bullet", "- You MUST read it.")
    'law'
    >>> kind_auto("numbered", "1. Run the tests.")
    'procedure'
  """
  if _PLUMBING_RE.search(text):
    return "cursor-plumbing"
  if _DATE_RE.search(text) or (_SHA_RE.search(text) and _PAST_RE.search(text)):
    return "narrative"
  if block == "code" or _EXAMPLE_LEAD_RE.match(text.lstrip()):
    return "example"
  body = _ITEM_MARK_RE.sub("", text.lstrip(), count=1)
  if (
    (block == "table-row" and _ANTI_RE.search(context))
    or _ANTI_LEAD_RE.match(body)
    or re.search(r"anti-?pattern", heading, re.I)
  ):
    return "anti-pattern"
  if _LAW_CASED_RE.search(text) or _LAW_WORDS_RE.search(text):
    return "law"
  if block == "numbered":
    return "procedure"
  return "contract"


def assign_ids(source: str, blocks: Iterable[Block]) -> list[Unit]:
  """Turn blocks of one source into units with ids and kinds.

  A repeat of the same normalized text within the source gets ``#2``,
  ``#3`` ... in document order; the first occurrence has no suffix.

  Args:
    source (str): Source name used as the id prefix.
    blocks (Iterable[Block]): Blocks of that source in document order.

  Returns:
    list[Unit]: Units in document order.

  Examples:
    >>> us = assign_ids("s", [Block("paragraph", "x", "", 1)] * 2)
    >>> [u.unit_id for u in us]
    ['s:2d711642', 's:2d711642#2']
  """
  seen: dict[str, int] = {}
  units: list[Unit] = []
  for b in blocks:
    norm = normalize(b.text)
    digest = sha256_text(norm)
    base = f"{source}:{digest[:8]}"
    seen[base] = seen.get(base, 0) + 1
    uid = base if seen[base] == 1 else f"{base}#{seen[base]}"
    units.append(
      Unit(
        uid,
        source,
        b.heading,
        kind_auto(b.block, b.text, b.heading, b.context),
        digest,
        excerpt(norm),
        b.block,
        b.line,
      )
    )
  return units


def source_path(source: str, checkout: Path, workspace: Path) -> Path:
  """Resolve a source name to a filesystem path.

  Args:
    source (str): Checkout-relative name or ``ws:`` + workspace-relative.
    checkout (Path): Git checkout root.
    workspace (Path): Workspace root.

  Returns:
    Path: Absolute path of the source (may not exist).

  Examples:
    >>> source_path("ws:CLAUDE.md", Path("/c"), Path("/w")).as_posix()
    '/w/CLAUDE.md'
  """
  if source.startswith(WS_PREFIX):
    return workspace / source[len(WS_PREFIX) :]
  return checkout / source


def list_sources(checkout: Path) -> list[str]:
  """List every source name, sorted.

  Args:
    checkout (Path): Git checkout root (for the ``*.mdc`` globs).

  Returns:
    list[str]: Sorted source names; ``.mdc`` files only where they exist.

  Examples:
    >>> "ws:CLAUDE.md" in list_sources(Path("/nonexistent"))
    True
  """
  names = {
    f.relative_to(checkout).as_posix()
    for tree in RULE_TREES
    for f in (checkout / tree).glob("*.mdc")
  }
  names.update(EXTRA_MARKDOWN_SOURCES)
  names.update(HOOK_MESSAGE_SOURCES)
  return sorted(names)


def split_source(source: str, text: str) -> list[Unit]:
  """Split one source's text with the splitter that fits its type.

  Args:
    source (str): Source name (``.py`` sources use the hook-message
      extractor, all others the Markdown splitter).
    text (str): Source text.

  Returns:
    list[Unit]: Units of the source in document order.

  Examples:
    >>> [u.block for u in split_source("a.md", "- x\\n\\ny")]
    ['bullet', 'paragraph']
  """
  if source.endswith(".py"):
    return assign_ids(source, split_python_messages(text))
  return assign_ids(source, split_markdown(text))


def file_freeze(path: Path) -> tuple[str, int, int]:
  """Hash and measure a file for the freeze.

  Args:
    path (Path): File to measure.

  Returns:
    tuple[str, int, int]: sha256 hex, byte count and line count.

  Raises:
    OSError: When the file cannot be read.

  Examples:
    >>> file_freeze(Path(__file__))[1] > 0
    True
  """
  data = path.read_bytes()
  return hashlib.sha256(data).hexdigest(), len(data), len(data.splitlines())


def build_inventory(
  checkout: Path = CHECKOUT, workspace: Path = WORKSPACE
) -> Inventory:
  """Split every present source and measure it.

  Args:
    checkout (Path): Git checkout root.
    workspace (Path): Workspace root for ``ws:`` sources.

  Returns:
    Inventory: Units, freeze rows and missing source names.

  Examples:
    >>> inv = build_inventory(Path("/nonexistent"), Path("/nonexistent"))
    >>> (inv.units, "ws:CLAUDE.md" in inv.missing)
    ([], True)
  """
  units: list[Unit] = []
  rows: list[tuple[str, str, int, int, int]] = []
  missing: list[str] = []
  for source in list_sources(checkout):
    path = source_path(source, checkout, workspace)
    if not path.is_file():
      missing.append(source)
      continue
    digest, size, nlines = file_freeze(path)
    found = split_source(source, path.read_text(encoding="utf-8"))
    units.extend(found)
    rows.append((source, digest, size, nlines, len(found)))
  return Inventory(units, rows, missing)


def parity_functions(checkout: Path = CHECKOUT) -> list[tuple[str, str]]:
  """List public hook functions for the enforcement parity TSV.

  Args:
    checkout (Path): Git checkout root.

  Returns:
    list[tuple[str, str]]: ``(function, module)`` pairs sorted by module
    then function; module is checkout-relative.

  Examples:
    >>> parity_functions(Path("/nonexistent"))
    []
  """
  defs = ast.FunctionDef | ast.AsyncFunctionDef
  pairs: list[tuple[str, str]] = []
  for rel in HOOK_MESSAGE_SOURCES:
    path = checkout / rel
    if path.is_file():
      tree = ast.parse(path.read_text(encoding="utf-8"))
      pairs.extend(
        (node.name, rel)
        for node in tree.body
        if isinstance(node, defs) and not node.name.startswith("_")
      )
  for path in sorted((checkout / "cursor-hooks").glob(PARITY_CHECK_GLOB)):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if any(isinstance(n, defs) and n.name == "main" for n in tree.body):
      pairs.append(("main", path.relative_to(checkout).as_posix()))
  return sorted(pairs, key=lambda p: (p[1], p[0]))


def tsv_text(header: Iterable[str], rows: Iterable[Iterable[object]]) -> str:
  """Render rows as TSV text with a header row and LF line ends.

  Args:
    header (Iterable[str]): Column names.
    rows (Iterable[Iterable[object]]): Data rows.

  Returns:
    str: TSV text (csv module quoting where a field needs it).

  Examples:
    >>> tsv_text(["a", "b"], [[1, "x"]])
    'a\\tb\\n1\\tx\\n'
  """
  buf = io.StringIO()
  writer = csv.writer(buf, delimiter="\t", lineterminator="\n")
  writer.writerow(list(header))
  writer.writerows(list(row) for row in rows)
  return buf.getvalue()


def read_tsv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
  """Read a TSV written by ``tsv_text``.

  Args:
    path (Path): TSV file.

  Returns:
    tuple[list[str], list[dict[str, str]]]: Header and rows; both empty
    when the file does not exist.

  Examples:
    >>> read_tsv(Path("/nonexistent.tsv"))
    ([], [])
  """
  if not path.is_file():
    return [], []
  with path.open(encoding="utf-8", newline="") as fh:
    reader = csv.DictReader(fh, delimiter="\t")
    rows = list(reader)
    return list(reader.fieldnames or []), rows


def render_map(units: list[Unit], old_rows: list[dict[str, str]]) -> str:
  """Render the clause map, keeping review columns of unchanged ids.

  A row keeps its review columns when the old map has the same id with the
  same ``text_sha256``; otherwise they take ``REVIEW_DEFAULTS``.

  Args:
    units (list[Unit]): Current units.
    old_rows (list[dict[str, str]]): Rows of the existing map.

  Returns:
    str: Map TSV text.

  Examples:
    >>> u = assign_ids("a.md", split_markdown("- x"))
    >>> render_map(u, []).splitlines()[1].split("\\t")[4:7]
    ['pending', 'pending', '']
  """
  old = {r["unit_id"]: r for r in old_rows}
  rows = []
  for u in units:
    prev = old.get(u.unit_id)
    keep = prev is not None and prev.get("text_sha256") == u.text_sha256
    review = [
      (prev.get(col) or "") if keep else default
      for col, default in REVIEW_DEFAULTS
    ]
    rows.append(
      [
        u.unit_id,
        u.source,
        u.heading,
        u.kind_auto,
        *review,
        u.text_sha256,
        u.excerpt,
      ]
    )
  return tsv_text(MAP_HEADER, rows)


def render_parity(
  pairs: list[tuple[str, str]], old_rows: list[dict[str, str]]
) -> str:
  """Render the enforcement parity list, keeping review columns.

  Args:
    pairs (list[tuple[str, str]]): ``(function, module)`` pairs.
    old_rows (list[dict[str, str]]): Rows of the existing parity TSV.

  Returns:
    str: Parity TSV text.

  Examples:
    >>> render_parity([("f", "m.py")], []).splitlines()[1]
    'f\\tm.py\\tpending\\tpending\\tpending'
  """
  old = {(r["function"], r["module"]): r for r in old_rows}
  rows = []
  for fn, mod in pairs:
    prev = old.get((fn, mod), {})
    rows.append(
      [fn, mod, *[prev.get(c) or PENDING for c in PARITY_REVIEW_COLUMNS]]
    )
  return tsv_text(PARITY_HEADER, rows)


def expected_files(
  checkout: Path = CHECKOUT, workspace: Path = WORKSPACE
) -> dict[str, str]:
  """Compute the generated TSVs as they should be on disk.

  Review ledgers are included only when missing on disk, so their rows are
  never rewritten.

  Args:
    checkout (Path): Git checkout root.
    workspace (Path): Workspace root.

  Returns:
    dict[str, str]: Checkout-relative path to expected file text.

  Raises:
    FileNotFoundError: When a declared source is missing.

  Examples:
    >>> try:
    ...   expected_files(Path("/nonexistent"), Path("/nonexistent"))
    ... except FileNotFoundError as exc:
    ...   print(str(exc).split(":")[0])
    missing sources
  """
  inv = build_inventory(checkout, workspace)
  if inv.missing:
    raise FileNotFoundError("missing sources: " + ", ".join(inv.missing))
  hist = checkout / HISTORY_DIR
  out = {
    f"{HISTORY_DIR}/{MAP_NAME}": render_map(
      inv.units, read_tsv(hist / MAP_NAME)[1]
    ),
    f"{HISTORY_DIR}/{SOURCES_NAME}": tsv_text(SOURCES_HEADER, inv.sources),
    f"{HISTORY_DIR}/{PARITY_NAME}": render_parity(
      parity_functions(checkout), read_tsv(hist / PARITY_NAME)[1]
    ),
  }
  for name, header, seed in LEDGERS:
    if not (hist / name).is_file():
      out[f"{HISTORY_DIR}/{name}"] = tsv_text(header, seed)
  return out


def main(argv: list[str] | None = None) -> int:
  """Run ``--write`` or ``--check`` against the checkout.

  ``--write`` rewrites every generated TSV that differs and creates missing
  ledgers; ``--check`` only reports drift.

  Args:
    argv (list[str] | None): Arguments (``sys.argv[1:]`` when None).

  Returns:
    int: 0 when written or up to date, 1 on drift, 2 on missing sources.

  Examples:
    >>> main(
    ...   [
    ...     "--check",
    ...     "--checkout",
    ...     "/nonexistent",
    ...     "--workspace",
    ...     "/nonexistent",
    ...   ]
    ... )
    2
  """
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  mode = parser.add_mutually_exclusive_group(required=True)
  mode.add_argument("--write", action="store_true", help="regenerate TSVs")
  mode.add_argument("--check", action="store_true", help="fail on drift")
  parser.add_argument("--checkout", type=Path, default=CHECKOUT)
  parser.add_argument("--workspace", type=Path, default=WORKSPACE)
  args = parser.parse_args(argv)
  try:
    want = expected_files(args.checkout, args.workspace)
  except FileNotFoundError as exc:
    print(f"rule_clause_inventory: {exc}", file=sys.stderr)
    return 2
  drift = []
  for rel, text in sorted(want.items()):
    path = args.checkout / rel
    if path.is_file() and path.read_text(encoding="utf-8") == text:
      continue
    drift.append(rel)
    if args.write:
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text(text, encoding="utf-8", newline="\n")
      print(f"wrote {rel}")
  if args.check and drift:
    for rel in drift:
      print(f"rule_clause_inventory: drift in {rel}", file=sys.stderr)
    print("Run with --write and review the diff.", file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())

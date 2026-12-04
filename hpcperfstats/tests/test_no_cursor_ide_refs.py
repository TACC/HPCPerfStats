"""Guard: no Cursor IDE references and no ``grok`` in the checkout.

The project is moving from Cursor to Claude Code. Two checks run
over every file ``git grep --untracked`` sees (tracked plus untracked, not
ignored), so a new file is covered before it is committed:

- IDE references: paths into the Cursor config (``.cursor/``,
  ``cursor-rules``, ``cursor-hooks``), ``.mdc`` rule files, Cursor-only tools
  (``CreatePlan``) and phrases such as "Cursor rule" or "Cursor hook"; in
  Markdown also the bare word ``Cursor``. Database cursors are not matched:
  lowercase ``cursor`` never matches, and capitalized DB-cursor phrases are
  exempt. ``docs/history/**`` is exempt (records keep their text), and so is
  the staged tree ``scripts/dev/claude-tree/**`` (verbatim rule text that the
  cut-over commit rewrites when it renames the tree into place), together
  with ``dev_setup_layout_known.py``, which quotes that tree's current
  references as known layout issues. Files that
  still hit are listed in ``cursor_ide_refs_allowlist.txt``; that list may
  only shrink (no new entry versus ``HEAD``, no entry for a file that is
  already clean) and ends empty when the migration finishes.
- ``grok`` in any case, anywhere, with no allowlist.

This module and its allowlist are exempt from both scans (they hold the
patterns and the file names).
"""

from __future__ import annotations

import re
import subprocess
from functools import cache
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_SELF = Path(__file__).resolve().relative_to(_REPO).as_posix()
_ALLOWLIST = Path(__file__).with_name("cursor_ide_refs_allowlist.txt")
_ALLOWLIST_REL = _ALLOWLIST.relative_to(_REPO).as_posix()
_EXEMPT_PATHSPECS = (f":!{_SELF}", f":!{_ALLOWLIST_REL}")

IDE_REF_RE = (
  r"\.cursor/|cursor-rules|cursor-hooks|\.mdc\b|\bCreatePlan\b|"
  r"Cursor (IDE|[Rr]ules?|[Hh]ooks?|Plan|[Ww]orkspace|Settings|[Hh]andoffs?"
  r"|[Ss]essions?|[Aa]gents?|[Cc]hats?|User Rules?)"
)
"""ERE run by ``git grep -E`` over every file (case-sensitive)."""

_DB_CURSOR_RE = re.compile(
  r"(?i)\b(db|database|sql|psycopg2?|server-side|named|spool|django)"
  r" cursors?\b|\bCursor (mock|double|inside|for|over|object|returned)\b"
)
"""Capitalized ``Cursor`` phrases that name a database cursor, not the IDE."""

_MD_CURSOR_RE = re.compile(r"\bCursor\b")


def _git_grep(*args: str) -> list[str]:
  """Run ``git grep`` over the worktree and return its output lines.

  Args:
    args (str): Options, pattern and pathspecs passed after ``git grep``.

  Returns:
    list[str]: Output lines; empty when nothing matched (exit status 1).

  Raises:
    RuntimeError: When git fails for a reason other than "no match".
  """
  proc = subprocess.run(
    ("git", "grep", "--untracked", "-I", *args),
    cwd=_REPO,
    capture_output=True,
    text=True,
    check=False,
  )
  if proc.returncode not in (0, 1):
    raise RuntimeError(f"git grep failed: {proc.stderr.strip()}")
  return proc.stdout.splitlines()


def markdown_line_names_ide(line: str) -> bool:
  """Return True when a Markdown line uses ``Cursor`` for the IDE.

  Args:
    line (str): One line of Markdown text.

  Returns:
    bool: True when ``Cursor`` remains after DB-cursor phrases are removed.
  """
  return bool(_MD_CURSOR_RE.search(_DB_CURSOR_RE.sub("", line)))


@cache
def ide_ref_files() -> frozenset[str]:
  """Return every non-exempt file that references the Cursor IDE.

  Returns:
    frozenset[str]: Repository-relative POSIX paths with at least one hit.
  """
  records = (
    ":!docs/history/**",
    ":!scripts/dev/claude-tree/**",
    ":!hpcperfstats/tests/dev_setup_layout_known.py",
  )
  pathspecs = (".", *records, *_EXEMPT_PATHSPECS)
  hits = set(_git_grep("-l", "-E", "-e", IDE_REF_RE, "--", *pathspecs))
  md_specs = ("*.md", *records, *_EXEMPT_PATHSPECS)
  for row in _git_grep("-n", "-w", "-e", "Cursor", "--", *md_specs):
    path, _lineno, text = row.split(":", 2)
    if markdown_line_names_ide(text):
      hits.add(path)
  return frozenset(hits)


def _read_allowlist(text: str) -> set[str]:
  """Parse allowlist text: one path per line, ``#`` comments ignored.

  Args:
    text (str): Contents of ``cursor_ide_refs_allowlist.txt``.

  Returns:
    set[str]: The listed repository-relative paths.
  """
  return {
    line.strip()
    for line in text.splitlines()
    if line.strip() and not line.lstrip().startswith("#")
  }


def test_no_cursor_ide_refs() -> None:
  """No file outside the allowlist references the Cursor IDE."""
  new = sorted(ide_ref_files() - _read_allowlist(_ALLOWLIST.read_text()))
  assert not new, (
    "Cursor IDE references in files not on the allowlist (name the Claude"
    " Code equivalent instead; DB-cursor wording is not matched):\n"
    + "\n".join(new)
  )


def test_allowlist_only_shrinks() -> None:
  """The allowlist names only files that still hit, and adds none vs HEAD."""
  allowed = _read_allowlist(_ALLOWLIST.read_text())
  stale = sorted(allowed - ide_ref_files())
  assert not stale, (
    "Allowlisted files no longer reference Cursor; delete these lines from "
    f"{_ALLOWLIST_REL}:\n" + "\n".join(stale)
  )
  head = subprocess.run(
    ("git", "show", f"HEAD:{_ALLOWLIST_REL}"),
    cwd=_REPO,
    capture_output=True,
    text=True,
    check=False,
  )
  if head.returncode == 0:
    added = sorted(allowed - _read_allowlist(head.stdout))
    assert not added, (
      "The allowlist may only shrink; entries added since HEAD:\n"
      + "\n".join(added)
    )


def test_db_cursor_wording_not_matched() -> None:
  """DB-cursor phrases pass and IDE phrases fail (positive control)."""
  assert not markdown_line_names_ide("Cursor mock returning rows.")
  assert not markdown_line_names_ide("Open a DB Cursor inside the txn.")
  assert not markdown_line_names_ide("conn.cursor() reads the spool cursor")
  assert markdown_line_names_ide("Open the project in Cursor first.")
  assert markdown_line_names_ide("Cursor reads .cursor/rules.")
  pattern = re.compile(IDE_REF_RE)
  assert not pattern.search("with connection.cursor() as cursor:")
  assert pattern.search("see hpcperfstats/cursor-rules/x.mdc")
  assert pattern.search("Read the Cursor rule first")


def test_grok_absent() -> None:
  """No file contains ``grok`` in any case (the rule was renamed)."""
  hits = _git_grep("-n", "-i", "-e", "grok", "--", ".", *_EXEMPT_PATHSPECS)
  assert not hits, "'grok' found:\n" + "\n".join(hits)

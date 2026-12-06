"""sync_smoke signatures table: shape, code drift, doc anchors, removals."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT

# isort: off
# sync_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core import logparse
from smoke_core.signature import (
  LINE_KINDS,
  ORIGINS,
  SIGNATURE_KINDS,
  TIERS,
  TRIGGERS,
)
from sync_smoke.profile import PROFILE
from sync_smoke.signatures import PLANNED_ITEMS, REMOVED_LINES, SIGNATURES
# isort: on

_ID = re.compile(r"[A-Z0-9][A-Z0-9-]*")
_DBLOAD = CHECKOUT_ROOT / "hpcperfstats" / "dbload"
_BY_ID = {s.id: s for s in SIGNATURES}
_LINES = [s for s in SIGNATURES if s.kind in LINE_KINDS]
_TOKENS = [s for s in SIGNATURES if s.kind == "token"]


def _sync_timedb_modules() -> list[Path]:
  return sorted(
    [
      *_DBLOAD.glob("sync_timedb*.py"),
      *_DBLOAD.glob("lib/sync_timedb*.py"),
      *_DBLOAD.glob("lib/daemon_*.py"),
    ]
  )


@cache
def _source(path: Path) -> str:
  return path.read_text(encoding="utf-8")


def _corpus(modules: tuple[str, ...]) -> str:
  paths = [*_sync_timedb_modules(), *(CHECKOUT_ROOT / m for m in modules)]
  return "\n".join(_source(p) for p in paths)


def _emitted(sig, corpus: str) -> bool:
  if sig.literal in corpus:
    return True
  if sig.kind != "token":
    return False
  # Omit-zeros counters are emitted as f"{key}={n}" from a key tuple.
  name = sig.literal.rstrip("=")
  return f'"{name}"' in corpus or f"'{name}'" in corpus


def _slug(heading: str) -> str:
  text = heading.strip().lower().replace("`", "")
  text = re.sub(r"[^\w\- ]", "", text)
  return text.replace(" ", "-")


def _anchors(doc: Path) -> set[str]:
  return {
    _slug(m.group(1))
    for m in re.finditer(r"^#{1,6} (.+)$", doc.read_text("utf-8"), re.M)
  }


def _removed_hits(removed: tuple[str, ...], root: Path) -> list[str]:
  """Return ``<path>: <literal>`` for removed lines still in docs or rules."""
  files = [
    *root.glob("docs/**/*.md"),
    *root.glob(".claude/rules/**/*.md"),
  ]
  return [
    f"{p.relative_to(root)}: {lit}"
    for p in sorted(files)
    for lit in removed
    if lit in p.read_text("utf-8")
  ]


def test_ids_unique_and_upper_kebab() -> None:
  ids = [s.id for s in SIGNATURES]
  assert len(ids) == len(set(ids))
  assert [i for i in ids if not _ID.fullmatch(i)] == []


@pytest.mark.parametrize("sig", SIGNATURES, ids=lambda s: s.id)
def test_field_values_valid(sig) -> None:
  assert sig.kind in SIGNATURE_KINDS
  assert sig.origin in ORIGINS
  assert sig.trigger in TRIGGERS
  assert sig.tiers and set(sig.tiers) <= set(TIERS)
  assert sig.planned_item is None or sig.planned_item in PLANNED_ITEMS
  assert sig.literal
  assert sig.trigger == "any" or sig.kind == "forbidden"
  if sig.origin in ("external", "facts", "absent"):
    assert sig.note, "non-code origins say where the text comes from"
    assert sig.planned_item is None


@pytest.mark.parametrize(
  "sig", [s for s in SIGNATURES if s.kind != "token"], ids=lambda s: s.id
)
def test_example_matches_and_carries_literal(sig) -> None:
  assert sig.literal in sig.example
  assert sig.pattern.search(sig.example), sig.example


@pytest.mark.parametrize("sig", _TOKENS, ids=lambda s: s.id)
def test_token_parent_is_a_line(sig) -> None:
  assert sig.parent in _BY_ID
  assert _BY_ID[sig.parent].kind in LINE_KINDS
  value = sig.pattern.search(f"x {sig.example} y")
  assert value is not None and value["value"] == "7"
  assert sig.pattern.search(f"x not_{sig.example}") is None


@pytest.mark.parametrize(
  "sig",
  [s for s in _LINES if s.origin != "facts"],
  ids=lambda s: s.id,
)
def test_parser_classifies_example(sig) -> None:
  rec = logparse.parse_line(
    f"2026-12-01T08:00:00Z [sync_timedb:main] {sig.example}",
    PROFILE.line_signatures,
  )
  assert rec is not None
  assert sig.id in rec.sig_ids
  rank = logparse.KIND_PRECEDENCE.index
  assert rank(rec.kind) <= rank(sig.kind)


@pytest.mark.parametrize("sig", SIGNATURES, ids=lambda s: s.id)
def test_doc_anchor_exists(sig) -> None:
  doc, _, anchor = sig.doc_anchor.partition("#")
  assert anchor, sig.doc_anchor
  path = CHECKOUT_ROOT / doc
  assert path.is_file(), doc
  assert anchor in _anchors(path), sig.doc_anchor


@pytest.mark.parametrize(
  "sig",
  [s for s in SIGNATURES if s.origin == "code" and s.planned_item is None],
  ids=lambda s: s.id,
)
def test_code_signature_is_emitted(sig) -> None:
  for module in sig.modules:
    assert (CHECKOUT_ROOT / module).is_file(), module
  assert _emitted(sig, _corpus(sig.modules)), (
    f"{sig.id}: {sig.literal!r} is not in any sync_timedb* module; rename "
    "the row or move the literal to REMOVED_LINES"
  )


@pytest.mark.parametrize(
  "sig", [s for s in SIGNATURES if s.origin == "absent"], ids=lambda s: s.id
)
def test_absent_signature_is_not_emitted(sig) -> None:
  assert sig.literal not in _corpus(sig.modules)


def test_removed_lines_left_code_docs_rules_and_table() -> None:
  corpus = _corpus(())
  assert [lit for lit in REMOVED_LINES if lit in corpus] == []
  literals = {s.literal for s in SIGNATURES}
  assert [lit for lit in REMOVED_LINES if lit in literals] == []
  assert _removed_hits(REMOVED_LINES, CHECKOUT_ROOT) == []


def test_removed_hits_finds_doc_and_rule_greps(tmp_path: Path) -> None:
  (tmp_path / "docs" / "how-to").mkdir(parents=True)
  (tmp_path / ".claude" / "rules").mkdir(parents=True)
  (tmp_path / "docs" / "how-to" / "a.md").write_text("grep 'old line x'\n")
  (tmp_path / ".claude" / "rules" / "r.md").write_text("old\n")
  assert _removed_hits(("old line x", "absent"), tmp_path) == [
    "docs/how-to/a.md: old line x"
  ]


def test_slug_matches_github_headings() -> None:
  assert _slug("Archive and day_close lines") == "archive-and-day_close-lines"
  assert _slug("Run T1 and T2") == "run-t1-and-t2"
  assert _slug("Ingest fails with `gnu tar tvf` failed") == (
    "ingest-fails-with-gnu-tar-tvf-failed"
  )


def test_every_line_kind_has_a_signature() -> None:
  kinds = {s.kind for s in _LINES}
  assert kinds >= set(LINE_KINDS) - {"error", "warn", "other"}


def test_facts_signature_matches_process_cmdline() -> None:
  sig = _BY_ID["FORBIDDEN-DUAL-ZSTD-RESTORE"]
  cmd = "zstd -d -q -o /d/2026-11-04.tar.decomp.tmp /d/2026-11-04.tar.zst"
  assert sig.pattern.search(cmd)["day"] == "2026-11-04"
  assert not sig.pattern.search("zstd -19 -o /d/2026-11-04.tar.zst /d/x.tar")

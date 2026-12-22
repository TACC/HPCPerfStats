"""listend_smoke signatures table: shape, code drift, doc anchors, removals."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT

# isort: off
# listend_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core import logparse
from smoke_core.signature import (
  LINE_KINDS,
  ORIGINS,
  SIGNATURE_KINDS,
  TIERS,
  TRIGGERS,
)
from listend_smoke.profile import PROFILE
from listend_smoke.signatures import REMOVED_LINES, SIG, SIGNATURES
# isort: on

_ID = re.compile(r"[A-Z0-9][A-Z0-9-]*")
_LINES = [s for s in SIGNATURES if s.kind in LINE_KINDS]
_TOKENS = [s for s in SIGNATURES if s.kind == "token"]
_BASE = (
  CHECKOUT_ROOT / "hpcperfstats" / "listend.py",
  CHECKOUT_ROOT / "hpcperfstats" / "dbload" / "lib" / "listend_db_ingest.py",
)


def _listend_modules() -> list[Path]:
  lib = CHECKOUT_ROOT / "hpcperfstats" / "dbload" / "lib"
  return [*_BASE, *sorted(lib.glob("daemon_*.py"))]


@cache
def _source(path: Path) -> str:
  return path.read_text(encoding="utf-8")


def _corpus(modules: tuple[str, ...]) -> str:
  paths = [*_listend_modules(), *(CHECKOUT_ROOT / m for m in modules)]
  return "\n".join(_source(p) for p in paths)


def _emitted(sig, corpus: str) -> bool:
  if sig.literal in corpus:
    return True
  if sig.kind != "token":
    return False
  # Census totals are emitted as f"{key}_total=" from a key tuple.
  name = sig.literal.rstrip("=")
  stem = name.removesuffix("_total")
  return any(f"{q}{n}{q}" in corpus for n in (name, stem) for q in "\"'")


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
  files = [*root.glob("docs/**/*.md"), *root.glob(".claude/rules/**/*.md")]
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
  assert sig.planned_item is None
  assert sig.literal
  if sig.origin in ("external", "facts", "absent"):
    assert sig.note, "non-code origins say where the text comes from"


@pytest.mark.parametrize("sig", _LINES, ids=lambda s: s.id)
def test_example_matches_and_carries_literal(sig) -> None:
  assert sig.literal in sig.example
  assert sig.pattern.search(sig.example), sig.example


@pytest.mark.parametrize("sig", _TOKENS, ids=lambda s: s.id)
def test_token_parent_is_a_line(sig) -> None:
  assert sig.parent in SIG
  assert SIG[sig.parent].kind in LINE_KINDS
  value = sig.pattern.search(f"x {sig.example} y")
  assert value is not None and value["value"] == "7"


@pytest.mark.parametrize("sig", _LINES, ids=lambda s: s.id)
def test_parser_classifies_example(sig) -> None:
  rec = logparse.parse_line(
    f"2026-12-04T18:07:00Z [listend:main] {sig.example}",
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
  "sig", [s for s in SIGNATURES if s.origin == "code"], ids=lambda s: s.id
)
def test_code_signature_is_emitted(sig) -> None:
  for module in sig.modules:
    assert (CHECKOUT_ROOT / module).is_file(), module
  assert _emitted(sig, _corpus(sig.modules)), (
    f"{sig.id}: {sig.literal!r} is not emitted by listend.py,"
    " listend_db_ingest.py, daemon_*.py or the row's modules; rename the"
    " row or move the literal to REMOVED_LINES"
  )


def test_removed_lines_left_code_docs_rules_and_table() -> None:
  corpus = _corpus(())
  assert [lit for lit in REMOVED_LINES if lit in corpus] == []
  literals = {s.literal for s in SIGNATURES}
  assert [lit for lit in REMOVED_LINES if lit in literals] == []
  assert _removed_hits(REMOVED_LINES, CHECKOUT_ROOT) == []


def test_removed_hits_finds_doc_and_rule_greps(tmp_path: Path) -> None:
  (tmp_path / "docs" / "reference").mkdir(parents=True)
  (tmp_path / ".claude" / "rules").mkdir(parents=True)
  (tmp_path / "docs" / "reference" / "a.md").write_text("grep conn_recycle=\n")
  (tmp_path / ".claude" / "rules" / "r.md").write_text("conn_recycle\n")
  assert _removed_hits(("conn_recycle=",), tmp_path) == [
    "docs/reference/a.md: conn_recycle="
  ]


def test_slug_matches_github_headings() -> None:
  assert _slug("Section 5 Error and broker lines") == (
    "section-5-error-and-broker-lines"
  )
  assert _slug("Section 4 listend census") == "section-4-listend-census"


def test_watcher_lines_need_their_own_reader() -> None:
  """Watcher lines carry their own script prefix; the driver drops them."""
  rec = logparse.parse_line(
    "2026-12-04T18:07:00Z [rabbitmq_watcher:main] "
    + SIG["WATCHER-LINE"].example,
    PROFILE.line_signatures,
  )
  assert rec is not None and "WATCHER-LINE" in rec.sig_ids
  assert logparse.daemon_records([rec], "listend") == []


def test_drop_stack_line_carries_the_shared_budget_total() -> None:
  """2026-12-22: the live DB byte budget is shared by every shard, so the
  drop stack line adds ``queued_bytes=`` (the total the budget caps) after
  the dropping shard's ``bytes=``; a line from an image before that still
  classifies, without the total."""
  sig = SIG["DB-DROP-STACK"]
  new = sig.pattern.search(sig.example)
  assert new is not None and new["queued_bytes"] == "8589000000"
  assert new["bytes"] == "268000000" and new["drops"] == "5812"
  old = sig.pattern.search(
    "listend db ingest drop stack shard=31 qsize=9 bytes=244310860"
    " drops=40 suppressed_n=2 n=1 threads=listend-db-31 stack=a"
  )
  assert old is not None and old["queued_bytes"] is None
  assert old["drops"] == "40"

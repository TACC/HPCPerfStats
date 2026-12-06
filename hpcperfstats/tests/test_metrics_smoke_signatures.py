"""metrics_smoke signatures table: shape, code drift, doc anchors, removals.

Every literal must still be emitted by the update_metrics modules (or the
row's own ``modules``), every doc anchor must exist in
``docs/reference/update-metrics-state-machine.md``, and every line the
table retired (``REMOVED_LINES``) must be gone from code, docs and rules.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT

# isort: off
# metrics_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core import logparse
from smoke_core.signature import (
  LINE_KINDS,
  ORIGINS,
  SIGNATURE_KINDS,
  TIERS,
  TRIGGERS,
)
from metrics_smoke.profile import PROFILE
from metrics_smoke.signatures import (
  ACTION_KINDS,
  BOOT_TOKENS,
  CENSUS_TOKENS,
  REMOVED_LINES,
  SIGNATURES,
)
# isort: on

_ID = re.compile(r"[A-Z0-9][A-Z0-9-]*")
_SIG = {s.id: s for s in SIGNATURES}
_LINES = [s for s in SIGNATURES if s.kind in LINE_KINDS]
_TOKENS = [s for s in SIGNATURES if s.kind == "token"]
_METRICS = CHECKOUT_ROOT / "hpcperfstats" / "analysis" / "metrics"
_BASE = (
  _METRICS / "update_metrics.py",
  _METRICS / "lib" / "metrics.py",
  _METRICS / "lib" / "performance_rank_refresher.py",
  _METRICS / "lib" / "prewarm_process_pool.py",
  _METRICS / "lib" / "columnar" / "codon_bridge.py",
)


def _update_metrics_modules() -> list[Path]:
  lib = CHECKOUT_ROOT / "hpcperfstats" / "dbload" / "lib"
  return [*_BASE, *sorted(lib.glob("daemon_*.py"))]


@cache
def _source(path: Path) -> str:
  return path.read_text(encoding="utf-8")


def _corpus(modules: tuple[str, ...]) -> str:
  paths = [*_update_metrics_modules(), *(CHECKOUT_ROOT / m for m in modules)]
  return "\n".join(_source(p) for p in paths)


def _emitted(sig, corpus: str) -> bool:
  if sig.literal in corpus:
    return True
  if sig.kind != "token":
    return False
  # Census groups and totals print as f"{name}=" from a name tuple.
  name = sig.literal.rstrip("=")
  return any(f"{q}{name}{q}" in corpus for q in "\"'")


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


@pytest.mark.parametrize("sig", _LINES, ids=lambda s: s.id)
def test_example_matches_and_carries_literal(sig) -> None:
  assert sig.literal in sig.example
  assert sig.pattern.search(sig.example), sig.example


@pytest.mark.parametrize("sig", _TOKENS, ids=lambda s: s.id)
def test_token_parent_is_a_line(sig) -> None:
  assert sig.parent in _SIG
  assert _SIG[sig.parent].kind in LINE_KINDS
  value = sig.pattern.search(f"x {sig.example} y")
  assert value is not None and value["value"] == "7"


@pytest.mark.parametrize("sig", _LINES, ids=lambda s: s.id)
def test_parser_classifies_example(sig) -> None:
  rec = logparse.parse_line(
    f"2026-12-04T18:07:00Z [update_metrics:main] {sig.example}",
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
    f"{sig.id}: {sig.literal!r} is not emitted by the update_metrics"
    " modules, daemon_*.py or the row's modules; rename the row or move"
    " the literal to REMOVED_LINES"
  )


def test_every_census_and_boot_token_has_a_row() -> None:
  ids = set(_SIG)

  def missing(parent: str, names: tuple[str, ...]) -> list[str]:
    return [
      n for n in names if f"{parent}-{n.upper().replace('_', '-')}" not in ids
    ]

  assert missing("CENSUS", CENSUS_TOKENS) == []
  assert missing("BOOT-READY", BOOT_TOKENS) == []


def test_census_backfill_db_token_reads_its_value() -> None:
  sig = _SIG["CENSUS-BACKFILL-DB"]
  m = sig.pattern.search("metrics census backfill_db(hourly)=stale:9 gc=x")
  assert m is not None and m["value"] == "stale:9"


def test_every_action_required_kind_has_its_rows() -> None:
  for kind, sig_ids in ACTION_KINDS.items():
    for sid in sig_ids:
      sig = _SIG[sid]
      assert sig.kind == "action_required"
      assert f"ACTION_REQUIRED kind={kind}" in sig.example, sid


def test_removed_lines_left_code_docs_rules_and_table() -> None:
  corpus = _corpus(())
  assert [lit for lit in REMOVED_LINES if lit in corpus] == []
  literals = {s.literal for s in SIGNATURES}
  assert [lit for lit in REMOVED_LINES if lit in literals] == []
  assert _removed_hits(REMOVED_LINES, CHECKOUT_ROOT) == []


def test_removed_hits_finds_doc_and_rule_greps(tmp_path: Path) -> None:
  (tmp_path / "docs" / "reference").mkdir(parents=True)
  (tmp_path / ".claude" / "rules").mkdir(parents=True)
  (tmp_path / "docs" / "reference" / "a.md").write_text("grep old_token=\n")
  (tmp_path / ".claude" / "rules" / "r.md").write_text("old_token\n")
  assert _removed_hits(("old_token=",), tmp_path) == [
    "docs/reference/a.md: old_token="
  ]


def test_emitted_rejects_a_literal_no_module_prints() -> None:
  sig = _SIG["STALL-EXIT"]
  assert _emitted(sig, _corpus(()))
  assert not _emitted(sig, "metrics scheduler: something else")


def test_slug_matches_github_headings() -> None:
  assert _slug("Section 7 Operator census") == "section-7-operator-census"
  assert _slug("Section 4.1 Process") == "section-41-process"

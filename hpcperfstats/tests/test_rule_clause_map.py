"""Cursor rule migration map: completeness, source freeze and review ledgers.

The map (docs/history/cursor-rule-migration-map.tsv) lists every clause unit
of the Cursor rule sources; scripts/dev/rule_clause_inventory.py produces
the units and writes the TSVs (``--write``). While the old sources exist:

- every unit the inventory produces is in the map exactly once, and the map
  has no other ids (``test_rule_clause_map_complete``);
- each source's sha256 equals docs/history/cursor-rule-migration-sources.tsv
  (``test_rule_sources_frozen``): a rule edit during the migration goes
  through the map, then ``--write``;
- every public hook function has an enforcement-parity row
  (``test_enforcement_parity_complete``).

Skips: ``test_rule_clause_map_complete`` and ``test_rule_sources_frozen``
skip with an explicit reason once the old trees (hpcperfstats/cursor-rules,
monitor/cursor-rules) or the inventory script are removed;
the freeze ends with its sources. ``test_enforcement_parity_complete`` skips
once cursor-hooks/ is gone, since there is nothing left to list. Workspace
sources (``ws:`` rows: the workspace CLAUDE.md and
.claude/cursor-agent-requested.md) exist only in the dev workspace, not in a
bare clone; their rows are skipped individually when the file is absent.
Destination validity, the ledger headers and the freeze negative control
always run.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import importlib.util
import shutil
import sys
from collections import Counter
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_WORKSPACE = _REPO.parent
_HIST = _REPO / "docs" / "history"
_SCRIPT = _REPO / "scripts" / "dev" / "rule_clause_inventory.py"
_OLD_TREES = ("hpcperfstats/cursor-rules", "monitor/cursor-rules")
_HOOKS = _REPO / "cursor-hooks"
_HOOK_MODULES = ("hpc_hook_lib.py", "hpc_claude_hooks.py")

MAP = _HIST / "cursor-rule-migration-map.tsv"
SOURCES = _HIST / "cursor-rule-migration-sources.tsv"
PARITY = _HIST / "cursor-rule-migration-enforcement-parity.tsv"
SCOPE_CHANGES = _HIST / "cursor-rule-migration-scope-changes.tsv"
HEADERS = {
  "cursor-rule-migration-map.tsv": [
    "unit_id",
    "source",
    "heading",
    "kind_auto",
    "kind",
    "destination",
    "dest_ref",
    "text_sha256",
    "excerpt",
  ],
  "cursor-rule-migration-sources.tsv": [
    "source",
    "sha256",
    "bytes",
    "lines",
    "units",
  ],
  "cursor-rule-migration-rewordings.tsv": ["unit_id", "old", "new", "reason"],
  "cursor-rule-migration-rule-questions.tsv": [
    "unit_ids",
    "question",
    "answer",
    "answered_by",
    "date",
  ],
  "cursor-rule-migration-scope-changes.tsv": [
    "change",
    "before",
    "after",
    "reason",
    "approved_by",
    "date",
  ],
  "cursor-rule-migration-enforcement-parity.tsv": [
    "function",
    "module",
    "new_home",
    "test",
    "status",
  ],
}
DESTINATIONS = {
  "rule",
  "skill",
  "hook",
  "permission",
  "docs-history",
  # The text stays in a tracked doc of its own (PLAN_TEMPLATE.md, CLAUDE.md).
  "doc",
  "dropped",
}
FILE_DESTINATIONS = {"rule", "skill", "docs-history", "doc"}
_STAGED_CLAUDE = _REPO / "scripts/dev/claude-tree/dot-claude"


def _dest_path(dest_ref: str) -> Path:
  """Return the file a ``dest_ref`` names today.

  A ``.claude/...`` ref or ``CLAUDE.md`` is the final path; until the
  cut-over that file only exists in the staged tree, so it resolves there
  while the tree exists.
  """
  if dest_ref.startswith(".claude/") and _STAGED_CLAUDE.is_dir():
    return _STAGED_CLAUDE / dest_ref.removeprefix(".claude/")
  if dest_ref == "CLAUDE.md" and _STAGED_CLAUDE.is_dir():
    return _STAGED_CLAUDE.parent / "CLAUDE.md.staged"
  return _REPO / dest_ref


KINDS = {
  "cursor-plumbing",
  "narrative",
  "example",
  "anti-pattern",
  "law",
  "procedure",
  "contract",
}

REQUIRE_SCOPE_APPROVAL = False
"""Whether every scope-change row must carry ``approved_by`` and ``date``.

False while triage is under way; set it to True before the migration
closes, so no weakening of a rule's force, load scope or enforcement lands
without operator approval.
"""

_SOURCES_PRESENT = _SCRIPT.is_file() and all(
  (_REPO / t).is_dir() for t in _OLD_TREES
)
requires_sources = pytest.mark.skipif(
  not _SOURCES_PRESENT,
  reason=(
    "old Cursor rule trees or rule_clause_inventory.py removed (commit 4):"
    " the source freeze and clause completeness ended with the sources"
  ),
)


def _read(path: Path) -> tuple[list[str], list[dict[str, str]]]:
  with path.open(encoding="utf-8", newline="") as fh:
    reader = csv.DictReader(fh, delimiter="\t")
    rows = list(reader)
    return list(reader.fieldnames or []), rows


def _source_path(source: str) -> Path:
  if source.startswith("ws:"):
    return _WORKSPACE / source[3:]
  return _REPO / source


def _sha256(path: Path) -> str:
  return hashlib.sha256(path.read_bytes()).hexdigest()


def _freeze_issues(rows: list[dict[str, str]], resolve) -> list[str]:
  """Return one message per frozen source whose sha256 changed."""
  issues = []
  for row in rows:
    path = resolve(row["source"])
    if path is None:
      continue
    if not path.is_file():
      issues.append(f"{row['source']}: frozen source is missing")
      continue
    got = _sha256(path)
    if got != row["sha256"]:
      issues.append(
        f"{row['source']}: sha256 {got[:12]} != frozen {row['sha256'][:12]}."
        " The rule freeze is D23: route the change through the map"
        " (scripts/dev/rule_clause_inventory.py --write, then review the"
        " map diff and its destinations)."
      )
  return issues


def _present(source: str) -> Path | None:
  """Resolve a source; None for a ws: source absent outside the workspace."""
  path = _source_path(source)
  if source.startswith("ws:") and not path.is_file():
    return None
  return path


def _load_inventory():
  spec = importlib.util.spec_from_file_location(
    "rule_clause_inventory", _SCRIPT
  )
  mod = importlib.util.module_from_spec(spec)
  sys.modules.setdefault("rule_clause_inventory", mod)
  spec.loader.exec_module(mod)
  return mod


def test_migration_tsvs_have_headers_and_lf():
  for name, header in HEADERS.items():
    path = _HIST / name
    raw = path.read_bytes()
    assert b"\r" not in raw, f"{name}: CRLF line ends"
    raw.decode("utf-8")
    assert _read(path)[0] == header, f"{name}: wrong header"


@requires_sources
def test_rule_clause_map_complete():
  rci = _load_inventory()
  inv = rci.build_inventory(_REPO, _WORKSPACE)
  missing = [s for s in inv.missing if not s.startswith("ws:")]
  assert not missing, f"declared sources missing: {missing}"
  _h, rows = _read(MAP)
  counts = Counter(r["unit_id"] for r in rows)
  dupes = sorted(uid for uid, n in counts.items() if n > 1)
  assert not dupes, f"unit ids listed more than once: {dupes[:10]}"
  produced = {u.unit_id for u in inv.units}
  checked = {s for s, *_ in inv.sources}
  in_map = {r["unit_id"] for r in rows if r["source"] in checked}
  absent = sorted(produced - in_map)
  extra = sorted(in_map - produced)
  unknown = sorted({r["source"] for r in rows} - set(rci.list_sources(_REPO)))
  assert not absent and not extra and not unknown, (
    f"map out of date: {len(absent)} units missing (e.g. {absent[:5]}),"
    f" {len(extra)} stale ids (e.g. {extra[:5]}), unknown sources"
    f" {unknown[:5]}. Run scripts/dev/rule_clause_inventory.py --write and"
    " review the diff (D23: rule edits go through the map)."
  )


@requires_sources
def test_rule_sources_frozen():
  _h, rows = _read(SOURCES)
  issues = _freeze_issues(rows, _present)
  rci = _load_inventory()
  listed = {r["source"] for r in rows}
  new = [
    s
    for s in rci.list_sources(_REPO)
    if s not in listed and _present(s) is not None
  ]
  issues += [
    f"{s}: new source not in the freeze (D23: route it through the map)"
    for s in new
  ]
  assert not issues, "\n".join(issues)


# pytest adds function attributes to the keywords, so ``-k freeze`` selects
# this test together with the negative control below.
test_rule_sources_frozen.freeze = True


def test_freeze_detects_changed_source(tmp_path):
  """Negative control: a one-byte change to a copied source is flagged."""
  _h, rows = _read(SOURCES)
  src = next(
    (
      _source_path(r["source"])
      for r in rows
      if _source_path(r["source"]).is_file()
    ),
    None,
  )
  copy = tmp_path / "source.mdc"
  if src is None:
    copy.write_text("# Rule\n- MUST keep the freeze\n", encoding="utf-8")
  else:
    shutil.copyfile(src, copy)
  frozen = [{"source": "copy", "sha256": _sha256(copy)}]
  assert _freeze_issues(frozen, lambda _s: copy) == []
  data = bytearray(copy.read_bytes())
  data[len(data) // 2] ^= 0x01
  copy.write_bytes(bytes(data))
  issues = _freeze_issues(frozen, lambda _s: copy)
  assert len(issues) == 1
  assert "copy" in issues[0]
  assert "D23" in issues[0]
  assert "through the map" in issues[0]


def test_rule_clause_destinations_valid():
  _h, rows = _read(MAP)
  issues = []
  for r in rows:
    if r["kind_auto"] not in KINDS:
      issues.append(f"{r['unit_id']}: kind_auto {r['kind_auto']!r}")
    if r["kind"] != "pending" and r["kind"] not in KINDS:
      issues.append(f"{r['unit_id']}: kind {r['kind']!r}")
    dest = r["destination"]
    if dest == "pending":
      continue
    if dest not in DESTINATIONS:
      issues.append(f"{r['unit_id']}: destination {dest!r}")
    elif dest == "dropped" and r["kind"] != "cursor-plumbing":
      issues.append(
        f"{r['unit_id']}: dropped needs kind cursor-plumbing, not {r['kind']!r}"
      )
    elif dest in FILE_DESTINATIONS and not (
      r["dest_ref"] and _dest_path(r["dest_ref"]).is_file()
    ):
      issues.append(f"{r['unit_id']}: dest_ref {r['dest_ref']!r} is not a file")
    elif dest in {"hook", "permission"} and not r["dest_ref"]:
      issues.append(f"{r['unit_id']}: {dest} destination needs a dest_ref")
  assert not issues, "\n".join(issues[:50])


def test_no_unapproved_scope_change():
  header, rows = _read(SCOPE_CHANGES)
  assert header == HEADERS[SCOPE_CHANGES.name]
  assert rows, "scope-changes ledger lost its seed rows"
  for r in rows:
    assert r["change"].strip(), f"row without a change name: {r}"
    assert r["reason"].strip(), f"{r['change']}: no reason"
    if REQUIRE_SCOPE_APPROVAL:
      assert r["approved_by"].strip() and r["date"].strip(), (
        f"{r['change']}: scope change not approved by the operator"
      )


def _public_hook_functions() -> set[tuple[str, str]]:
  found = set()
  defs = (ast.FunctionDef, ast.AsyncFunctionDef)
  for name in _HOOK_MODULES:
    tree = ast.parse((_HOOKS / name).read_text(encoding="utf-8"))
    found.update(
      (n.name, f"cursor-hooks/{name}")
      for n in tree.body
      if isinstance(n, defs) and not n.name.startswith("_")
    )
  for path in _HOOKS.glob("check-*.py"):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if any(isinstance(n, defs) and n.name == "main" for n in tree.body):
      found.add(("main", f"cursor-hooks/{path.name}"))
  return found


@pytest.mark.skipif(
  not _HOOKS.is_dir(),
  reason="cursor-hooks/ removed (commit 4): nothing left to list",
)
def test_enforcement_parity_complete():
  _h, rows = _read(PARITY)
  listed = Counter((r["function"], r["module"]) for r in rows)
  dupes = sorted(k for k, n in listed.items() if n > 1)
  now = _public_hook_functions()
  missing = sorted(now - set(listed))
  gone = sorted(set(listed) - now)
  assert not dupes and not missing and not gone, (
    f"parity rows: missing {missing}, for removed functions {gone},"
    f" duplicated {dupes}. Run scripts/dev/rule_clause_inventory.py --write."
  )

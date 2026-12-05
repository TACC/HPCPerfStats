"""Rule migration ledgers: headers, destinations, scope changes, freeze.

The ledgers in docs/history/ (``cursor-rule-migration-*.tsv``) record where
every clause unit of the pre-migration rule sources went. The tests keep
them readable (headers, LF line ends), point every destination at a file
that exists, give every scope change a reason, and prove with a negative
control that the source-hash freeze check flags a changed file.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_WORKSPACE = _REPO.parent
_HIST = _REPO / "docs" / "history"

MAP = _HIST / "cursor-rule-migration-map.tsv"
SOURCES = _HIST / "cursor-rule-migration-sources.tsv"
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
_STAGED_CLAUDE = _REPO / ".claude"


def _dest_path(dest_ref: str) -> Path:
  """Return the file a ``dest_ref`` names today.

  A ``.claude/...`` ref or ``CLAUDE.md`` is the final path; until the
  cut-over that file only exists in the staged tree, so it resolves there
  while the tree exists.
  """
  if dest_ref.startswith(".claude/") and _STAGED_CLAUDE.is_dir():
    return _STAGED_CLAUDE / dest_ref.removeprefix(".claude/")
  if dest_ref == "CLAUDE.md" and _STAGED_CLAUDE.is_dir():
    return _STAGED_CLAUDE.parent / "CLAUDE.md"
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
        " The rule freeze is D23: route the change through the map."
      )
  return issues


def test_migration_tsvs_have_headers_and_lf():
  for name, header in HEADERS.items():
    path = _HIST / name
    raw = path.read_bytes()
    assert b"\r" not in raw, f"{name}: CRLF line ends"
    raw.decode("utf-8")
    assert _read(path)[0] == header, f"{name}: wrong header"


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
  copy = tmp_path / "source.md"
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

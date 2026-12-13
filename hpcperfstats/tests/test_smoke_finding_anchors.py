"""Every ``doc:`` anchor a deploy smoke report can emit resolves to a doc.

``smoke_core.report.doc_anchor`` derives the tag of each sync, listend and
metrics finding (check anchor, then signature anchor, then profile doc);
the site smoke tags every finding with ``site_smoke.report.DOC_ANCHOR``.
These tests run the derivation over every check id (sub ids included) and
the harness / coverage ids of each real part, and require the doc file to
exist and the ``#slug`` (when present) to be one of its headings, GitHub
style. Every check id of those parts must carry its own ``doc_anchor``
with a ``#slug`` whose section names the id. Law 6 of
``post-deploy-checks-in-smoke.md``.

Attributes:
  CHECKOUT (Path): Git checkout root.
  PARTS (tuple[tuple[str, str], ...]): ``(package, checks module)`` per
    pipeline daemon part.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

from hpcperfstats.tests import sync_smoke_import  # noqa: F401

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from site_smoke.report import DOC_ANCHOR
from smoke_core import report as R
from smoke_core.analyze import check_anchors
# isort: on

CHECKOUT = Path(__file__).resolve().parents[2]
PARTS = (
  ("sync_smoke", "tiers"),
  ("listend_smoke", "checks"),
  ("metrics_smoke", "checks"),
)


def _slug(heading: str) -> str:
  text = heading.strip().lower().replace("`", "")
  text = re.sub(r"[^\w\- ]", "", text)
  return text.replace(" ", "-")


def _section(anchor: str) -> str | None:
  """Return the text under the anchor's heading.

  The section runs to the next heading of the same or a higher level; an
  anchor without a slug gives the whole doc. None when the doc or the
  heading is missing.
  """
  path, _, slug = anchor.partition("#")
  doc = CHECKOUT / path
  if not doc.is_file():
    return None
  text = doc.read_text("utf-8")
  if not slug:
    return text
  heads = list(re.finditer(r"^(#{1,6}) (.+)$", text, re.M))
  for i, m in enumerate(heads):
    if _slug(m.group(2)) == slug:
      level = len(m.group(1))
      end = next(
        (h.start() for h in heads[i + 1 :] if len(h.group(1)) <= level),
        len(text),
      )
      return text[m.end() : end]
  return None


def _resolves(anchor: str) -> str | None:
  """Return why ``anchor`` does not resolve, or None when it does."""
  path, _, slug = anchor.partition("#")
  if not (CHECKOUT / path).is_file():
    return f"{path} missing"
  return None if _section(anchor) is not None else f"{path} has no #{slug}"


@pytest.mark.parametrize(("package", "module"), PARTS)
def test_every_emitted_anchor_of_a_part_resolves(package, module):
  profile = importlib.import_module(f"{package}.profile").PROFILE
  checks = importlib.import_module(f"{package}.{module}").CHECKS
  anchors = check_anchors(checks)
  ids = [cid for spec in checks for cid in (spec.id, *spec.sub_ids)]
  ids += [
    profile.harness_id("LOG"),
    profile.harness_id("FACTS"),
    f"{profile.id_prefix}-COVERAGE-ROLE-MAIN",
    f"{profile.id_prefix}-DEPLOY-KIND-TIER",
  ]
  bad = {
    fid: why
    for fid in ids
    if (why := _resolves(R.doc_anchor(fid, profile, anchors)))
  }
  assert bad == {}


@pytest.mark.parametrize(("package", "module"), PARTS)
def test_check_anchors_resolve(package, module):
  checks = importlib.import_module(f"{package}.{module}").CHECKS
  bad = {
    cid: why
    for cid, anchor in check_anchors(checks).items()
    if (why := _resolves(anchor))
  }
  assert bad == {}


@pytest.mark.parametrize(("package", "module"), PARTS)
def test_every_check_id_has_a_section_that_names_it(package, module):
  checks = importlib.import_module(f"{package}.{module}").CHECKS
  anchors = check_anchors(checks)
  bad = {}
  for cid in (cid for spec in checks for cid in (spec.id, *spec.sub_ids)):
    anchor = anchors.get(cid, "")
    section = _section(anchor) if "#" in anchor else None
    if section is None:
      bad[cid] = anchor or "no doc_anchor"
    elif cid not in section:
      bad[cid] = f"{anchor} does not name {cid}"
  assert bad == {}


def test_a_section_stops_at_the_next_heading():
  section = _section(
    "docs/reference/update-metrics-state-machine.md"
    "#section-71-deploy-smoke-checks"
  )
  assert "`METRICS-FRESH-COVERAGE`" in section
  assert "## Section 8" not in section


def test_site_doc_anchor_resolves():
  assert _resolves(DOC_ANCHOR) is None


def test_every_site_harness_part_anchor_resolves():
  from site_smoke.report import PART_REPORTS

  assert PART_REPORTS["site"][1] == DOC_ANCHOR
  bad = {
    part: anchor
    for part, (_, anchor) in PART_REPORTS.items()
    if _resolves(anchor) is not None
  }
  assert bad == {}


def test_an_unknown_anchor_is_caught():
  assert _resolves("docs/index.md#no-such-heading-here")
  assert _resolves("docs/no-such-doc.md")

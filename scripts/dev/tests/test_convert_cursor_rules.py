"""Tests of the Cursor-to-Claude rule converter (convert_cursor_rules.py).

The router-coverage test proves the converted ``paths:`` match at least
every path the Cursor router (``hook_task_router``) matched, over the
tracked files plus synthetic paths for untracked targets.
"""

from __future__ import annotations

import csv
import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPT = Path(__file__).resolve().parents[1] / "convert_cursor_rules.py"
_spec = importlib.util.spec_from_file_location("convert_cursor_rules", _SCRIPT)
ccr = importlib.util.module_from_spec(_spec)
sys.modules["convert_cursor_rules"] = ccr
_spec.loader.exec_module(ccr)

CHECKOUT = ccr.CHECKOUT
STAGED = ccr.DEFAULT_OUT
SYNTHETIC = (
  ".cursor/plans/x.plan.md",
  ".cursor/plans/sub/y.plan.md",
  ".cursor/rules/x.mdc",
  ".cursor/hooks.json",
  ".cursor/hooks/x.py",
  ".cursor/skills/unlazy/SKILL.md",
  "hpcperfstats.ini",
  "hpcperfstats/hpcperfstats.ini",
  "test_runs/x",
  ".unlazy/x",
  ".unlazy/scope/gates/leaf.md",
  ".unlazy-retired/x",
  "docs/plans/x.plan.md",
)
ALWAYS_ON = {
  "agent-discipline-core",
  "every-error-regression-test",
  "plan-completion-gate",
  "workspace-guardrails",
  "workspace-layout-and-python-env",
}
SKILLS = {
  "chat-analysis-for-rules",
  "duplicate-threshold-helper-mandate",
  "exhaustive-error-path-analysis",
  "feature-removal-doc-sweep",
  "homebrew-missing-components",
  "local-compose-db-lifecycle-for-web-tests",
  "pipeline-endpoint-required-query-params",
  "test-runs-output-directory",
  "xalt-correctness-checks",
  "monitor-test-runs-output-directory",
}


@pytest.fixture(scope="module")
def files() -> list[str]:
  return ccr.tracked_files(CHECKOUT)


@pytest.fixture(scope="module")
def results(files: list[str]) -> list:
  return ccr.convert(CHECKOUT, files)


@pytest.fixture(scope="module")
def router():
  sys.path.insert(0, str(CHECKOUT / ccr.ROUTER_DIR))
  try:
    import hook_task_router
  finally:
    sys.path.pop(0)
  return hook_task_router


@pytest.fixture(scope="module")
def written(tmp_path_factory, results) -> Path:
  out = tmp_path_factory.mktemp("dot-claude")
  ccr.write_tree(results, out)
  return out


def _old_match(router, path: str, entry) -> bool:
  cands = {path, "HPCPerfStats/" + path, router.normalize_repo_path(path)}
  return any(router.entry_matches_path(c, entry) for c in cands)


def _frontmatter(text: str):
  if not text.startswith("---\n"):
    return None
  return yaml.safe_load(text.split("---\n", 2)[1])


def test_tracked_files_leave_out_staged_output(files):
  """Regression: once the staged tree was committed, its own files fed back.

  The router's ``*/docs/*.md`` then matched the staged setup doc, and the
  coverage proof failed on a path that only exists until the cut-over.
  """
  assert files
  assert not [f for f in files if f.startswith("scripts/dev/claude-tree/")]


def test_converter_paths_cover_router(results, files, router):
  universe = sorted(set(files) | set(SYNTHETIC))
  entries = router.HPCPERFSTATS_ROUTER_ENTRIES + router.MONITOR_ROUTER_ENTRIES
  misses = []
  checked = 0
  for conv in results:
    if conv.kind != "rule" or "always-on" in conv.tags:
      continue
    tree = conv.source.tree
    mine = [
      e
      for e in entries
      if f"{conv.source.name}.mdc" in (r.lower() for r in e["rules"])
    ]
    for entry in mine:
      for path in universe:
        new = ccr.relocate(path, tree)
        mon = new.startswith(ccr.MONITOR_PREFIXES)
        if mon != (tree == ccr.MONITOR):
          continue
        if not _old_match(router, path, entry):
          continue
        checked += 1
        if not any(ccr.glob_match(g, new) for g in conv.paths):
          misses.append((conv.dest, entry["id"], path))
  assert checked > 5000
  assert not misses, sorted({(d, e) for d, e, _ in misses})


def test_converter_relocation_map():
  cases = {
    (".cursor/plans/*", "container"): ".plans/*",
    ("hpcperfstats/cursor-rules/**", "container"): ".claude/rules/**",
    ("hpcperfstats/cursor-rules/x.mdc", "container"): ".claude/rules/x.md",
    (".cursor/rules/**", "container"): ".claude/rules/**",
    (".cursor/rules/**", "monitor"): ".claude/rules/monitor/**",
    ("monitor/cursor-rules/**", "monitor"): ".claude/rules/monitor/**",
    ("cursor-hooks/*", "container"): ".claude/hooks/*",
    ("cursor-hooks/**", "container"): ".claude/hooks/**",
    ("cursor-hooks/hooks.json", "container"): ".claude/settings.json",
    (".cursor/hooks.json", "monitor"): ".claude/settings.json",
    (".cursor/skills/x", "container"): ".claude/skills/x",
    ("**/cursor-rules/bokeh*.mdc", "container"): ".claude/rules/**/bokeh*.md",
    (
      "hpcperfstats/tests/test_cursor_hooks.py",
      "container",
    ): "hpcperfstats/tests/test_claude_hooks.py",
    ("hpcperfstats/x.py", "container"): "hpcperfstats/x.py",
  }
  for (value, tree), want in cases.items():
    assert ccr.relocate(value, tree) == want, value
  assert ccr.widen_fnmatch(".plans/*") == [".plans/**"]


def test_converted_paths_name_no_cursor_locations(results):
  bad = re.compile(r"\.cursor/|cursor-hooks/|cursor-rules/|\.mdc$|test_cursor")
  hits = [(r.dest, p) for r in results for p in r.paths if bad.search(p)]
  assert not hits


def test_converter_imports_relative(results, written):
  imports = [(r.dest, i) for r in results for i in r.imports]
  assert imports, "router docs produce at least one import"
  for dest, line in imports:
    target = (CHECKOUT / ".claude" / dest).parent / line[1:]
    assert target.resolve().is_file(), (dest, line)
    text = (written / dest).read_text(encoding="utf-8")
    assert text.rstrip("\n").splitlines()[-1] == line
  assert ccr.import_lines(["docs/a.md"], "rules/x.md") == ["@../../docs/a.md"]
  assert ccr.import_lines(["docs/a.md"], "rules/monitor/x.md") == [
    "@../../../docs/a.md"
  ]


def test_always_on_handling(results, written):
  container_always = {
    r.source.name
    for r in results
    if r.source.tree == ccr.CONTAINER and r.source.always_on
  }
  assert container_always == ALWAYS_ON
  for r in results:
    if not r.source.always_on:
      continue
    fm = _frontmatter((written / r.dest).read_text(encoding="utf-8"))
    if r.source.tree == ccr.CONTAINER:
      assert fm is None, r.dest
    else:
      assert set(fm) == {"paths"} and "monitor/**" in fm["paths"], r.dest


def test_skill_fallback(results, written):
  skills = {Path(r.dest).parent.name for r in results if r.kind == "skill"}
  assert skills == SKILLS
  for r in results:
    if r.kind != "skill":
      continue
    fm = _frontmatter((written / r.dest).read_text(encoding="utf-8"))
    assert set(fm) == {"name", "description"}
    assert fm["name"] == Path(r.dest).parent.name
    assert 0 < len(fm["description"]) <= ccr.SKILL_DESC_LIMIT
  rules = [r for r in results if r.kind == "rule"]
  assert all(r.paths or r.source.name in ALWAYS_ON for r in rules)


def test_no_double_monitor_prefix_and_tree_split(results, files):
  monitor_files = [f for f in files if f.startswith("monitor/")]
  for r in results:
    for p in r.paths:
      assert not p.startswith("monitor/monitor/"), (r.dest, p)
      assert "HPCPerfStats/" not in p, (r.dest, p)
      if r.source.tree == ccr.MONITOR:
        assert p.startswith(ccr.MONITOR_PREFIXES), (r.dest, p)
      else:
        assert not p.startswith("monitor/"), (r.dest, p)
    if r.source.tree == ccr.CONTAINER and r.paths:
      hit = [
        f for f in monitor_files if any(ccr.glob_match(g, f) for g in r.paths)
      ]
      assert not hit, (r.dest, hit[:3])
  dests = {r.dest for r in results}
  assert "rules/plan-completion-gate.md" in dests
  assert "rules/monitor/plan-completion-gate.md" in dests


def test_backtick_bare_at_tokens(results, written):
  assert ccr.backtick_at_tokens("use @/api/generated here") == (
    "use `@/api/generated` here"
  )
  assert ccr.backtick_at_tokens("mail a@b.org") == "mail a@b.org"
  assert ccr.backtick_at_tokens("```\n@keep\n```\n") == "```\n@keep\n```\n"
  assert ccr.backtick_at_tokens("`@x` and @y.") == "`@x` and `@y`."
  bokeh = (
    written / "rules/bokeh-version-and-vendor-patch-upgrade.md"
  ).read_text(encoding="utf-8")
  assert "`@bokeh/bokehjs`" in bokeh
  imports = {i for r in results for i in r.imports}
  for r in results:
    text = (written / r.dest).read_text(encoding="utf-8")
    fence = False
    for line in text.splitlines():
      if re.match(r"^\s*(```|~~~)", line):
        fence = not fence
        continue
      if fence or line in imports:
        continue
      prose = re.sub(r"(`+)[^`]*?\1", "", line)
      if r.kind == "skill" and line.startswith("description: "):
        continue
      assert not re.search(r"(?<![\w`@])@\S", prose), (r.dest, line)


def test_frontmatter_yaml_parses(results, written):
  for r in results:
    text = (written / r.dest).read_text(encoding="utf-8")
    fm = _frontmatter(text)
    if r.kind == "skill" or (
      r.source.always_on and r.source.tree == "container"
    ):
      continue
    assert set(fm) == {"paths"}, r.dest
    assert fm["paths"] == sorted(set(fm["paths"])) == r.paths
    body = text.split("---\n", 2)[2]
    assert body.startswith(f"# {r.source.title}\n\n"), r.dest


def test_body_layout_keeps_text(results, written):
  r = next(x for x in results if x.dest == "rules/surgical-bug-fix-mandate.md")
  text = (written / r.dest).read_text(encoding="utf-8")
  body = text.split("---\n", 2)[2]
  assert body.startswith(
    "# Surgical Bug-Fix Mandate\n\nApply when fixing bugs, refactoring"
  )
  assert "**Activation:**" in body
  assert body.count("# Surgical Bug-Fix Mandate") == 1


def test_parse_mdc_variants():
  scal, globs, body = ccr.parse_mdc(
    '---\ndescription: d\nglobs:\n  - "a/**"\n  - b/*.py\nalwaysApply: true\n'
    "--- \n\n# T\n"
  )
  assert scal["alwaysApply"] == "true"
  assert globs == ["a/**", "b/*.py"]
  assert body == "\n# T\n"
  assert ccr.parse_mdc("# T\nx\n") == ({}, [], "# T\nx\n")
  assert ccr.parse_mdc("---\nglobs: **/m/*.py,x/{a,b}.c\n---\n")[1] == [
    "**/m/*.py",
    "x/{a,b}.c",
  ]


def test_widen_fnmatch_covers_fnmatch(files):
  import fnmatch

  pats = [
    "hpcperfstats/*.py",
    "monitor/src/*gpu*",
    "*/.unlazy/*",
    "docs/how-to/operate/*.md",
    "listend.py",
    "hpcperfstats/site/*/migrations/*",
    "tests/*README.md",
  ]
  universe = [*files, "a/.unlazy/b/c", "x/y/listend.py"]
  for pat in pats:
    widened = ccr.widen_fnmatch(pat)
    for f in universe:
      base = "/" not in pat and fnmatch.fnmatch(f.rsplit("/", 1)[-1], pat)
      if fnmatch.fnmatch(f, pat) or base:
        assert any(ccr.glob_match(g, f) for g in widened), (pat, f)


def test_glob_match_semantics():
  assert ccr.glob_match("a/*.py", "a/b.py")
  assert not ccr.glob_match("a/*.py", "a/b/c.py")
  assert ccr.glob_match("a/**", "a/b/c")
  assert ccr.glob_match("**/x", "x")
  assert ccr.glob_match("**/x", "p/q/x")
  assert ccr.glob_match("src/{a,b}.c", "src/b.c")
  assert not ccr.glob_match("x", "p/x")


def test_rerun_is_deterministic(results, written, tmp_path):
  ccr.write_tree(ccr.convert(CHECKOUT), tmp_path)
  first = {
    p.relative_to(written): p.read_bytes()
    for p in written.rglob("*")
    if p.is_file()
  }
  second = {
    p.relative_to(tmp_path): p.read_bytes()
    for p in tmp_path.rglob("*")
    if p.is_file()
  }
  assert first == second


def _triaged_outputs() -> set[str]:
  """Staged files whose source has a reviewed destination in the clause map.

  Triage rewrites (or merges away) those files on purpose, so only the
  untriaged rest must still equal a fresh conversion.
  """
  map_tsv = CHECKOUT / "docs/history/cursor-rule-migration-map.tsv"
  with map_tsv.open(newline="", encoding="utf-8") as fh:
    rows = list(csv.DictReader(fh, delimiter="\t"))
  sources = {r["source"] for r in rows if r["destination"] != "pending"}
  # Triage may also create a file with no converter source of its own.
  out = {
    r["dest_ref"].split("#", 1)[0].removeprefix(".claude/")
    for r in rows
    if r["destination"] in {"rule", "skill"}
    and r["dest_ref"].startswith(".claude/")
  }
  for src in sources:
    stem = src.rsplit("/", 1)[-1].removesuffix(".mdc")
    if src.startswith("hpcperfstats/cursor-rules/"):
      out |= {f"rules/{stem}.md", f"skills/{stem}/SKILL.md"}
    elif src.startswith("monitor/cursor-rules/"):
      out |= {f"rules/monitor/{stem}.md", f"skills/monitor-{stem}/SKILL.md"}
  return out


def test_staged_tree_is_current(written):
  """Every untriaged staged file equals a fresh conversion."""
  if not (STAGED / "rules").is_dir():
    pytest.skip("staged tree not generated yet")
  triaged = _triaged_outputs()
  fresh = {
    str(p.relative_to(written)): p.read_bytes()
    for p in written.rglob("*.md")
    if str(p.relative_to(written)) not in triaged
  }
  for rel, data in fresh.items():
    assert (STAGED / rel).read_bytes() == data, rel
  staged_rules = {
    str(p.relative_to(STAGED))
    for p in (STAGED / "rules").rglob("*.md")
    if p.name != "README.md"
  }
  assert staged_rules - triaged == {k for k in fresh if k.startswith("rules/")}


def test_converter_rejects_long_skill_description(tmp_path):
  """A long skill description fails the run instead of being truncated."""
  rules = tmp_path / "hpcperfstats" / "cursor-rules"
  rules.mkdir(parents=True)
  (tmp_path / "monitor" / "cursor-rules").mkdir(parents=True)
  (rules / "huge.mdc").write_text(
    "---\ndescription: " + "x" * 1600 + "\n---\n# Huge\n", encoding="utf-8"
  )
  hooks = tmp_path / ccr.ROUTER_DIR
  hooks.mkdir()
  (hooks / "hook_task_router.py").write_text(
    "HPCPERFSTATS_ROUTER_ENTRIES = []\nMONITOR_ROUTER_ENTRIES = []\n",
    encoding="utf-8",
  )
  sys.modules.pop("hook_task_router", None)
  try:
    with pytest.raises(ValueError, match="description over limit"):
      ccr.convert(tmp_path, files=[])
  finally:
    sys.modules.pop("hook_task_router", None)

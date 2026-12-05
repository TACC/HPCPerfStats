"""Tests for scripts/dev/cutover.py (plan commit 4) on a tiny fake checkout.

Each test builds a git repo under ``tmp_path`` with a staged tree, old rule
trees, an old hook tree and docs that reference them, then checks the
refusals (protected checkout, dirty tree), the staged rename map, the rule
reference table, a full run with its commit, and that a second run is a
no-op. Old IDE names are built from the module's constants, as the guard
test scans this file too.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location(
  "cutover", CHECKOUT / "scripts/dev/cutover.py"
)
cutover = importlib.util.module_from_spec(_SPEC)
sys.modules["cutover"] = cutover
_SPEC.loader.exec_module(cutover)

SFX = cutover.OLD_SUFFIX
CONT = cutover.CONTAINER_OLD
MON = cutover.MONITOR_OLD
STAGE = cutover.STAGING
GIT_ENV = {
  "GIT_AUTHOR_NAME": "t",
  "GIT_AUTHOR_EMAIL": "t@example.org",
  "GIT_COMMITTER_NAME": "t",
  "GIT_COMMITTER_EMAIL": "t@example.org",
}


def _git(repo: Path, *args: str) -> str:
  return subprocess.run(
    ("git", "-C", str(repo), *args),
    check=True,
    capture_output=True,
    text=True,
  ).stdout


def _write(repo: Path, files: dict[str, str]) -> None:
  for rel, text in files.items():
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
  for k, v in GIT_ENV.items():
    monkeypatch.setenv(k, v)
  root = tmp_path / "clone"
  root.mkdir()
  _git(root, "init", "-q", "-b", "main")
  _write(
    root,
    {
      f"{STAGE}/CLAUDE.md.staged": "# Project\n",
      f"{STAGE}/CLAUDE.local.md.example": "# local\n",
      f"{STAGE}/dot-claude/settings.json": '{"new": true}\n',
      f"{STAGE}/dot-claude/hooks/hpc_claude_hooks.py": "print()\n",
      f"{STAGE}/dot-claude/rules/a.md": "# A\nsee m" + SFX + "\n",
      f"{STAGE}/dot-claude/rules/monitor/a.md": "# MA\nsee a" + SFX + "\n",
      f"{STAGE}/dot-claude/rules/monitor/m.md": "# M\n",
      f"{STAGE}/dot-claude/skills/s/SKILL.md": "# S\n",
      f"{STAGE}/docs/set-up-a-dev-environment.md": "# Set up\n",
      ".claude/settings.json": '{"old": true}\n',
      cutover.OLD_SETUP_DOC: "# old\n",
      f"{CONT}/a{SFX}": "old a\n",
      f"{MON}/a{SFX}": "old monitor a\n",
      f"{cutover.OLD_HOOKS}/x.py": "x = 1\n",
      "docs/index.md": (
        f"- `{CONT}/a{SFX}`\n- bare m{SFX} and s{SFX}\n- gone{SFX}\n"
        "- [setup](how-to/develop/set-up-the-agent-workspace.md)\n"
        f"- glob `{CONT}/*{SFX}`\n"
      ),
      "monitor/README.md": f"see a{SFX} and `{MON}/a{SFX}`\n",
      "docs/history/old.md": f"was `{CONT}/a{SFX}`\n",
    },
  )
  _git(root, "add", "-A")
  _git(root, "commit", "-q", "-m", "base")
  return root


def test_refuses_the_checkout_holding_the_script() -> None:
  with pytest.raises(cutover.CutoverError, match="protected"):
    cutover.check_target(CHECKOUT, apply_here=False)
  assert CHECKOUT in cutover.protected_paths()
  assert Path("/data/HPCPerfStats/HPCPerfStats") in cutover.protected_paths()


def test_refuses_protected_target_unless_apply_here(
  repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  monkeypatch.setattr(cutover, "PROTECTED_DEFAULTS", (str(repo),))
  with pytest.raises(cutover.CutoverError, match="protected"):
    cutover.run(repo)
  assert cutover.check_target(repo, apply_here=True) == repo.resolve()
  assert cutover.main(["--target", str(repo)]) == 2
  assert (repo / STAGE).is_dir()


@pytest.mark.parametrize("kind", ["untracked", "modified"])
def test_refuses_dirty_target(repo: Path, kind: str) -> None:
  if kind == "untracked":
    (repo / "new.txt").write_text("x\n")
  else:
    (repo / "docs/index.md").write_text("changed\n")
  head = _git(repo, "rev-parse", "HEAD")
  with pytest.raises(cutover.CutoverError, match="dirty"):
    cutover.run(repo)
  assert (repo / STAGE).is_dir()
  assert _git(repo, "rev-parse", "HEAD") == head


def test_refuses_non_toplevel(repo: Path) -> None:
  with pytest.raises(cutover.CutoverError, match="top of a git checkout"):
    cutover.check_target(repo / "docs", apply_here=False)


def test_rename_map() -> None:
  dest = cutover.staged_destination
  assert dest(f"{STAGE}/CLAUDE.md.staged") == "CLAUDE.md"
  assert dest(f"{STAGE}/CLAUDE.local.md.example") == "CLAUDE.local.md.example"
  assert dest(f"{STAGE}/dot-claude/settings.json") == ".claude/settings.json"
  assert (
    dest(f"{STAGE}/dot-claude/rules/monitor/x.md")
    == ".claude/rules/monitor/x.md"
  )
  assert dest(f"{STAGE}/docs/set-up-a-dev-environment.md") == (
    cutover.NEW_SETUP_DOC
  )
  with pytest.raises(cutover.CutoverError, match="no destination"):
    dest(f"{STAGE}/stray.txt")


def test_stray_staged_file_stops_before_any_move(repo: Path) -> None:
  _write(repo, {f"{STAGE}/stray.txt": "x\n"})
  _git(repo, "add", "-A")
  _git(repo, "commit", "-q", "-m", "stray")
  with pytest.raises(cutover.CutoverError, match="stray.txt"):
    cutover.run(repo)
  assert (repo / STAGE / "CLAUDE.md.staged").is_file()
  assert not (repo / "CLAUDE.md").exists()


def test_reference_table(repo: Path) -> None:
  cutover.step_rename(repo, cutover.Report())
  table = cutover.build_rule_table(repo)
  assert table.container == {
    "a": ".claude/rules/a.md",
    "s": ".claude/skills/s/SKILL.md",
  }
  assert table.monitor == {
    "a": ".claude/rules/monitor/a.md",
    "m": ".claude/rules/monitor/m.md",
  }
  tsv = cutover.format_rule_table(table).splitlines()
  assert tsv[0] == "old\tnew"
  assert f"{MON}/m{SFX}\t.claude/rules/monitor/m.md" in tsv
  rep = cutover.Report()
  out = cutover.rewrite_rule_refs(
    f"x ../../{CONT}/a{SFX} y a{SFX} z gone{SFX}", "docs/x.md", table, rep
  )
  assert out == f"x .claude/rules/a.md y .claude/rules/a.md z gone{SFX}"
  assert rep.unmapped == {f"gone{SFX}": {"docs/x.md"}}


def test_monitor_skill_collision_maps_to_monitor_name(tmp_path: Path) -> None:
  for name in ("t", "monitor-t", "monitor-solo"):
    _write(tmp_path, {f".claude/skills/{name}/SKILL.md": "x\n"})
  table = cutover.build_rule_table(tmp_path)
  assert table.monitor == {"t": ".claude/skills/monitor-t/SKILL.md"}
  assert table.container["t"] == ".claude/skills/t/SKILL.md"
  assert table.container["monitor-solo"] == (
    ".claude/skills/monitor-solo/SKILL.md"
  )


def test_full_run_then_second_run_is_noop(repo: Path, tmp_path: Path) -> None:
  guard = CHECKOUT / cutover.GUARD_TEST
  allow = repo / cutover.GUARD_ALLOWLIST
  (repo / cutover.GUARD_TEST).parent.mkdir(parents=True)
  shutil.copy(guard, repo / cutover.GUARD_TEST)
  allow.write_text("# header\ndocs/index.md\nREADME.md\n")
  _git(repo, "add", "-A")
  _git(repo, "commit", "-q", "-m", "guard")
  base = _git(repo, "rev-parse", "HEAD").strip()
  table_out = tmp_path / "table.tsv"

  report = cutover.run(repo, table_out=table_out)

  assert (repo / "CLAUDE.md").read_text() == "# Project\n"
  assert (repo / "CLAUDE.local.md.example").is_file()
  assert (repo / ".claude/settings.json").read_text() == '{"new": true}\n'
  assert (repo / cutover.NEW_SETUP_DOC).is_file()
  for gone in (STAGE, CONT, MON, cutover.OLD_HOOKS, cutover.OLD_SETUP_DOC):
    assert not (repo / gone).exists(), gone
  index = (repo / "docs/index.md").read_text()
  assert "`.claude/rules/a.md`" in index
  assert (
    "bare .claude/rules/monitor/m.md and .claude/skills/s/SKILL.md" in index
  )
  assert f"gone{SFX}" in index
  assert "set-up-a-dev-environment.md" in index
  assert f"`{CONT}/*{SFX}`" in index
  readme = (repo / "monitor/README.md").read_text()
  assert (
    readme
    == "see .claude/rules/monitor/a.md and `.claude/rules/monitor/a.md`\n"
  )
  assert (repo / ".claude/rules/a.md").read_text() == (
    "# A\nsee .claude/rules/monitor/m.md\n"
  )
  assert (repo / ".claude/rules/monitor/a.md").read_text() == (
    "# MA\nsee .claude/rules/monitor/a.md\n"
  )
  assert (repo / "docs/history/old.md").read_text() == f"was `{CONT}/a{SFX}`\n"
  assert table_out.read_text().startswith("old\tnew\n")
  assert allow.read_text() == "# header\ndocs/index.md\n"
  assert "docs/index.md" in report.guard_hits
  assert _git(repo, "rev-parse", "HEAD~1").strip() == base
  assert _git(repo, "status", "--porcelain") == ""
  stat = _git(repo, "diff", "-M", "--stat=200", "HEAD~1")
  assert "dot-claude => .claude}/hooks/hpc_claude_hooks.py" in stat

  head = _git(repo, "rev-parse", "HEAD")
  again = cutover.run(repo)
  assert again.steps == [f"{repo.resolve()} is already cut over; nothing to do"]
  assert _git(repo, "rev-parse", "HEAD") == head
  assert _git(repo, "status", "--porcelain") == ""


def test_rename_moves_submodule_and_repoints_skill_link(repo: Path) -> None:
  """Regression: step 1 listed regular files only.

  The unlazy skill is a submodule (gitlink) and awesome-code-cleanup a
  relative symlink into the vendor submodule; both were skipped and then
  deleted with the staging dir.
  """
  sub = f"{STAGE}/dot-claude/skills/unlazy"
  (repo / sub).mkdir(parents=True)
  sha = _git(repo, "rev-parse", "HEAD").strip()
  _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},{sub}")
  _write(
    repo,
    {
      ".gitmodules": (
        f'[submodule "unlazy"]\n\tpath = {sub}\n'
        "\turl = https://example.invalid/unlazy.git\n"
      ),
      "vendor/v/skills/clean/SKILL.md": "# clean\n",
    },
  )
  link = repo / STAGE / "dot-claude/skills/clean"
  link.symlink_to("../../../../../vendor/v/skills/clean")
  assert (link / "SKILL.md").is_file()
  _git(repo, "add", "-A")
  _git(repo, "commit", "-q", "-m", "links")
  cutover.step_rename(repo, cutover.Report())
  new_link = repo / ".claude/skills/clean"
  assert new_link.is_symlink()
  assert (new_link / "SKILL.md").read_text() == "# clean\n"
  assert not link.is_symlink()
  staged = _git(repo, "ls-files", "-s", "--", ".claude/skills/unlazy")
  assert staged.startswith("160000 ")
  assert "path = .claude/skills/unlazy" in (repo / ".gitmodules").read_text()


def test_no_commit_leaves_changes_unstaged(repo: Path) -> None:
  head = _git(repo, "rev-parse", "HEAD")
  cutover.run(repo, commit=False)
  assert _git(repo, "rev-parse", "HEAD") == head
  assert _git(repo, "status", "--porcelain")
  assert (repo / "CLAUDE.md").is_file()


def test_missing_patch_text_is_reported_not_fatal(tmp_path: Path) -> None:
  _write(tmp_path, {"a.txt": "hello\n"})
  rep = cutover.Report()
  patches = [
    cutover.Patch("a.txt", "hello", "bye"),
    cutover.Patch("a.txt", "absent", "x"),
    cutover.Patch("missing.txt", "a", "b"),
  ]
  assert cutover.apply_patches(tmp_path, patches, rep) == 1
  assert (tmp_path / "a.txt").read_text() == "bye\n"
  assert len(rep.skipped_patches) == 2


def test_rule_alias_can_target_a_renamed_rule(repo: Path) -> None:
  """Regression: aliases resolved only to skills.

  The old React rule was kept under a new rule name (operator 2026-12-04),
  so its references must resolve to ``.claude/rules/react-nextjs-frontend.md``.
  """
  _write(repo, {f"{STAGE}/dot-claude/rules/react-nextjs-frontend.md": "# R\n"})
  _git(repo, "add", "-A")
  _git(repo, "commit", "-q", "-m", "renamed rule")
  cutover.step_rename(repo, cutover.Report())
  table = cutover.build_rule_table(repo)
  old = f"react-next-ts-{cutover.OLD_NAME}-rule"
  assert old in cutover.RULE_ALIASES
  assert table.container[old] == ".claude/rules/react-nextjs-frontend.md"


def test_template_patches_match_the_real_template(tmp_path: Path) -> None:
  """Regression: PLAN_TEMPLATE kept old rule-tree and tool wording.

  Every template patch must match the checkout's template exactly as often
  as it expects, or commit 4 would leave that wording behind silently.
  """
  tpl = "docs/plans/PLAN_TEMPLATE.md"
  _write(tmp_path, {tpl: (CHECKOUT / tpl).read_text()})
  table = cutover.build_rule_table(CHECKOUT)
  patches = [p for p in cutover.group_f_patches(table) if p.path == tpl]
  rep = cutover.Report()
  assert cutover.apply_patches(tmp_path, patches, rep) == len(patches)
  assert not rep.skipped_patches, rep.skipped_patches
  text = (tmp_path / tpl).read_text()
  for gone in ("StrReplace", "isProject", "MONITOR_ROUTER_ENTRIES"):
    assert gone not in text


def test_module_has_no_guard_hits() -> None:
  text = (CHECKOUT / "scripts/dev/cutover.py").read_text()
  assert not re.search(cutover._RULE_REF_RE.pattern, text)
  for token in (cutover.OLD_RULE_DIR, cutover.OLD_HOOKS, cutover.OLD_SUFFIX):
    assert token not in text


def test_staged_paths_in_python_survive_the_rename() -> None:
  """Regression: a staged path split into ``/ "claude-tree"`` segments.

  The formatter put each segment of a test's staged-skill path on its own
  line, the rename table no longer matched, and the test read a deleted
  path after commit 4. After the renames, no staging-tree segment may be
  left in tracked Python outside the cut-over itself, a fixture that
  builds its own temp tree, and the inventory exclusion a Group F patch
  rewrites.
  """
  skip = {
    "scripts/dev/cutover.py",
    "hpcperfstats/tests/test_dev_setup_layout.py",
    "scripts/python_def_inventory.py",
  }
  files = subprocess.run(
    ["git", "ls-files", "*.py"],
    cwd=CHECKOUT,
    capture_output=True,
    text=True,
    check=True,
  ).stdout.split()
  renames = cutover.path_renames(CHECKOUT)
  left = [
    f
    for f in files
    if f not in skip
    and not f.startswith("scripts/dev/tests/")
    and re.search(
      r'"(claude-tree|dot-claude)"',
      cutover.apply_renames((CHECKOUT / f).read_text(), renames),
    )
  ]
  assert left == [], left

"""Regression: test-only paths must stay out of the Docker build context.

See dockerignore-test-artifacts-sync.mdc - update this module when adding new
test-only path conventions or .dockerignore baseline patterns.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path


def _repo_root() -> Path:
  return Path(__file__).resolve().parents[2]


def _dockerignore_patterns(repo_root: Path) -> list[str]:
  patterns: list[str] = []
  for line in (repo_root / ".dockerignore").read_text().splitlines():
    line = line.strip()
    if line and not line.startswith("#"):
      patterns.append(line)
  return patterns


def _normalize_dockerignore_rel(rel_path: str) -> str:
  """Normalize a context-relative path for dockerignore matching.

  Only strips repeated ``./`` prefixes (and a single leading ``/``). Do **not**
  use ``str.lstrip('./')`` - that also strips the leading dot from ``.build/``.
  """
  rel = rel_path.replace("\\", "/")
  while rel.startswith("./"):
    rel = rel[2:]
  return rel.lstrip("/")


def _match_dockerignore(rel_path: str, pattern: str) -> bool:
  rel = _normalize_dockerignore_rel(rel_path)
  pattern = pattern.strip()
  if not pattern:
    return False

  if pattern.endswith("/"):
    dir_pat = pattern[:-1]
    if dir_pat == "**":
      return True
    if "**" in dir_pat:
      prefix, _, suffix = dir_pat.partition("**/")
      if prefix and not (rel == prefix.rstrip("/") or rel.startswith(prefix)):
        return False
      if suffix:
        return (
          f"/{suffix}/" in f"/{rel}/"
          or rel.endswith(f"/{suffix}")
          or rel == suffix
        )
      return True
    if dir_pat.startswith("**/"):
      name = dir_pat[3:]
      return (
        f"/{name}/" in f"/{rel}/" or rel.startswith(f"{name}/") or rel == name
      )
    return rel == dir_pat or rel.startswith(f"{dir_pat}/")

  if fnmatch.fnmatch(rel, pattern):
    return True

  # Docker's leading **/ also matches zero directories (root conftest.py).
  if pattern.startswith("**/") and fnmatch.fnmatch(rel, pattern[3:]):
    return True

  if "**" in pattern:
    regex = "^" + fnmatch.translate(pattern).replace(r"\*\*", ".*") + "$"
    if re.match(regex, rel):
      return True

  return fnmatch.fnmatch(rel.split("/")[-1], pattern)


def _is_excluded(rel_path: str, patterns: list[str]) -> bool:
  rel = _normalize_dockerignore_rel(rel_path)
  if rel.startswith("monitor/"):
    return True
  excluded = False
  for pattern in patterns:
    if pattern.startswith("!"):
      neg = pattern[1:].strip().lstrip("/")
      if neg.endswith("/**"):
        prefix = neg[:-3].rstrip("/")
        if rel == prefix or rel.startswith(f"{prefix}/"):
          excluded = False
      else:
        neg = neg.rstrip("/")
        if rel == neg or rel.startswith(f"{neg}/"):
          excluded = False
      continue
    if _match_dockerignore(rel, pattern):
      excluded = True
  return excluded


def _normalized(rel_path: str) -> str:
  """Return ``rel_path`` with ``/`` separators and no leading ``./``.

  ``str.lstrip("./")`` would also strip the dot of ``.github/`` or
  ``.claude/``, so only the exact ``./`` prefix is removed.
  """
  return rel_path.replace("\\", "/").removeprefix("./")


def _is_under_excluded_tree(rel_path: str) -> bool:
  rel = _normalized(rel_path)
  prefixes = (
    "node_modules/",
    ".venv/",
    ".pytest_cache/",
    ".cursor/",
    "test_runs/",
    "monitor/",
    "hpcperfstats-tools/",
  )
  if rel.startswith(prefixes):
    return True
  return bool(rel.startswith("tests/") or "/tests/" in f"/{rel}/")


def _looks_like_non_runtime_dev_artifact(rel_path: str) -> bool:
  rel = _normalized(rel_path)
  if _is_under_excluded_tree(rel):
    return False
  if rel.startswith(
    (
      "hpcperfstats/cursor-rules/",
      "docs/",
      ".build/",
      ".github/",
      "staticfiles/",
      "hpcperfstats-tools/",
      ".claude/",
      ".plans/",
      ".unlazy/",
      ".unlazy-retired/",
      "scripts/dev/",
    )
  ):
    return True
  if rel.startswith("CLAUDE") and rel.endswith((".md", ".md.example")):
    return True
  if rel.endswith(".mdc"):
    return True
  if rel == "hpcperfstats/site/frontend/README.md":
    return True
  name = rel.split("/")[-1]
  if name.startswith("docker-compose") and (
    name.endswith((".yaml", ".yaml.example"))
  ):
    return True
  return name == ".DS_Store"


def _looks_like_test_artifact(rel_path: str) -> bool:
  rel = _normalized(rel_path)
  if _is_under_excluded_tree(rel):
    return False
  if rel == "hpcperfstats/site/lib/machine/test_login.py":
    return False
  parts = rel.split("/")
  if "tests" in parts:
    return True
  if rel.startswith("test_runs/"):
    return True
  if "/__tests__/" in f"/{rel}/":
    return True

  name = parts[-1]
  if name.endswith((".test.ts", ".test.tsx")):
    return True
  if name.startswith("test_") and name.endswith(".py"):
    return True
  if name == "conftest.py":
    return True
  if "/test-utils/" in f"/{rel}/" or "/test-fixtures/" in f"/{rel}/":
    return True
  if rel.startswith("hpcperfstats/site/frontend/test/"):
    return True
  if name in {
    "vitest.config.ts",
    "setupTests.ts",
    "axe-test-utils.ts",
    "playwright_axe.py",
  }:
    return True
  return bool(rel.startswith("scripts/test_") and rel.endswith(".sh"))


def test_dockerignore_lists_required_test_patterns():
  content = (_repo_root() / ".dockerignore").read_text()
  required = (
    "**/tests/",
    "test_runs/",
    "**/conftest.py",
    "scripts/test_*.sh",
    "**/*.test.ts",
    "**/__tests__/",
    "hpcperfstats/site/frontend/test/",
  )
  for pattern in required:
    assert pattern in content, f"missing .dockerignore pattern: {pattern}"


def test_dockerignore_lists_required_dev_patterns():
  content = (_repo_root() / ".dockerignore").read_text()
  required = (
    "hpcperfstats/cursor-rules/",
    "**/*.mdc",
    "docs/",
    "docker-compose*.yaml",
    ".build/",
    ".github/",
    "hpcperfstats/site/frontend/README.md",
    "hpcperfstats-tools/",
    ".claude/",
    "CLAUDE*.md",
    ".plans/",
    ".unlazy/",
    ".unlazy-retired/",
    "scripts/dev/",
    "vendor/",
  )
  for pattern in required:
    assert pattern in content, f"missing .dockerignore pattern: {pattern}"


def test_dot_dir_paths_keep_their_leading_dot():
  """Regression: ``lstrip("./")`` turned ``.github/x`` into ``github/x``.

  The dev-artifact scan then never matched a dot-directory prefix, so a
  ``.github/`` or ``.claude/`` file missing from .dockerignore went unseen.
  """
  assert _normalized("./.github/workflows/a.yaml") == ".github/workflows/a.yaml"
  assert _looks_like_non_runtime_dev_artifact(".github/workflows/a.yaml")
  assert _looks_like_non_runtime_dev_artifact(".claude/settings.json")
  assert _looks_like_non_runtime_dev_artifact("CLAUDE.md")
  assert not _looks_like_non_runtime_dev_artifact("hpcperfstats/listend.py")


def test_recursive_patterns_cover_root_paths_without_duplicates():
  """A leading **/ matches at the root, so tests/ and conftest.py need no copy."""
  patterns = _dockerignore_patterns(_repo_root())
  assert "tests/" not in patterns
  assert "conftest.py" not in patterns
  assert _is_excluded("conftest.py", patterns)
  assert _is_excluded("tests/pipeline_e2e/test_x.py", patterns)
  assert _is_excluded("hpcperfstats/site/conftest.py", patterns)


def test_dockerignore_drops_retired_top_level_dirs():
  """The retired top-level artifacts/ tree (now test_runs/) stays unlisted."""
  assert "artifacts/" not in _dockerignore_patterns(_repo_root())


def test_pipeline_rebuild_frontend_staging_not_excluded():
  """Dockerfile hpcperfstats-pipeline-refresh COPY needs this tree in context."""
  content = (_repo_root() / ".dockerignore").read_text()
  assert "!.build/pipeline-rebuild-frontend/" in content
  assert "!.build/pipeline-rebuild-frontend/**" in content
  patterns = _dockerignore_patterns(_repo_root())
  assert not _is_excluded(
    ".build/pipeline-rebuild-frontend/machine/index.html", patterns
  )
  assert _is_excluded(".build/other-scratch.txt", patterns)


def test_root_readme_not_excluded_from_docker_build_context():
  patterns = _dockerignore_patterns(_repo_root())
  assert not _is_excluded("README.md", patterns)


def test_git_directory_not_excluded_from_docker_build_context():
  """SPA bake copies .git into frontend-builder; must not be dockerignored."""
  content = (_repo_root() / ".dockerignore").read_text()
  lines = [
    line.strip()
    for line in content.splitlines()
    if line.strip() and not line.strip().startswith("#")
  ]
  assert ".git" not in lines
  assert ".git/" not in lines
  patterns = _dockerignore_patterns(_repo_root())
  assert not _is_excluded(".git/HEAD", patterns)


def test_dockerfile_copies_git_for_spa_bake_and_strips_from_runtime():
  dockerfile = (
    _repo_root() / "services-conf" / "pipeline_web.Dockerfile"
  ).read_text()
  assert "COPY .git /home/hpcperfstats/.git" in dockerfile
  assert (
    "apk add --no-cache bash git" in dockerfile
    or "apk add --no-cache git" in dockerfile
  )
  assert "rm -rf /home/hpcperfstats/.git" in dockerfile
  # Must resolve SHA in the build RUN (not ENV=unknown before npm).
  assert "git -C /home/hpcperfstats rev-parse HEAD" in dockerfile
  assert "safe.directory" in dockerfile
  assert (
    "ENV HPCPERFSTATS_GIT_COMMIT=$HPCPERFSTATS_GIT_COMMIT" not in dockerfile
  )
  # Strip must appear after the full-tree COPY into the Python base stage.
  copy_idx = dockerfile.find("COPY --chown=hpcperfstats:hpcperfstats . .")
  strip_idx = dockerfile.find("rm -rf /home/hpcperfstats/.git")
  assert copy_idx >= 0 and strip_idx > copy_idx


def test_all_test_artifacts_excluded_from_docker_build_context():
  repo_root = _repo_root()
  patterns = _dockerignore_patterns(repo_root)
  missing: list[str] = []

  for path in repo_root.rglob("*"):
    if not path.is_file():
      continue
    rel = path.relative_to(repo_root).as_posix()
    if not _looks_like_test_artifact(rel):
      continue
    if not _is_excluded(rel, patterns):
      missing.append(rel)

  assert not missing, (
    "test artifacts not covered by .dockerignore (first 20):\n"
    + "\n".join(missing[:20])
  )


def test_all_non_runtime_dev_artifacts_excluded_from_docker_build_context():
  repo_root = _repo_root()
  patterns = _dockerignore_patterns(repo_root)
  missing: list[str] = []

  for path in repo_root.rglob("*"):
    if not path.is_file():
      continue
    rel = path.relative_to(repo_root).as_posix()
    if not _looks_like_non_runtime_dev_artifact(rel):
      continue
    if not _is_excluded(rel, patterns):
      missing.append(rel)

  assert not missing, (
    "non-runtime dev artifacts not covered by .dockerignore (first 20):\n"
    + "\n".join(missing[:20])
  )

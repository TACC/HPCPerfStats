"""Regression: site assets (SPA build, Django templates) ship in wheels/sdists."""

import fnmatch
import subprocess
import tomllib
from pathlib import Path, PurePosixPath

_REPO = Path(__file__).resolve().parents[2]
# Built separately by the frontend-builder image stage; its export lands in
# hpcperfstats_site/static/, which MANIFEST.in ships as a whole.
_FRONTEND_PREFIX = "hpcperfstats/site/frontend/"


def _manifest_selects(rel: str) -> bool:
  """
  Apply MANIFEST.in recursive-include/-exclude lines, in order, to one path.

  Args:
    rel (str): Checkout-relative POSIX path.

  Returns:
    bool: True when the last matching line includes the path.
  """
  selected = False
  text = (_REPO / "MANIFEST.in").read_text(encoding="utf-8")
  for line in text.splitlines():
    words = line.split()
    if not words or words[0].startswith("#"):
      continue
    action, directory, *patterns = words
    assert action in ("recursive-include", "recursive-exclude"), line
    name = PurePosixPath(rel).name
    if rel.startswith(directory.rstrip("/") + "/") and any(
      fnmatch.fnmatchcase(name, pattern) for pattern in patterns
    ):
      selected = action == "recursive-include"
  return selected


def _package_data_selects(rel: str) -> bool:
  """
  Return True when a pyproject package-data glob matches the path.

  Args:
    rel (str): Checkout-relative POSIX path.

  Returns:
    bool: True when some package's glob matches the package-relative path.
  """
  data = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
  for package, globs in data["tool"]["setuptools"]["package-data"].items():
    package_dir = package.replace(".", "/") + "/"
    if rel.startswith(package_dir) and any(
      PurePosixPath(rel.removeprefix(package_dir)).full_match(glob)
      for glob in globs
    ):
      return True
  return False


def test_manifest_in_includes_site_static_tree():
  text = (_REPO / "MANIFEST.in").read_text(encoding="utf-8")
  assert "recursive-include hpcperfstats/site/hpcperfstats_site/static" in text


def test_pyproject_package_data_includes_site_static_globs():
  pyproject = _REPO / "pyproject.toml"
  data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
  pkg_data = data["tool"]["setuptools"]["package-data"]
  site_static = pkg_data.get("hpcperfstats.site.hpcperfstats_site", [])
  assert any("static/" in entry for entry in site_static)


def test_every_tracked_site_html_is_packaged():
  """A tracked Django template missing from the sdist 500s at render time."""
  tracked = subprocess.run(
    ["git", "-C", str(_REPO), "ls-files", "--", "hpcperfstats/site"],
    check=True,
    capture_output=True,
    text=True,
  ).stdout.splitlines()
  html = [
    rel
    for rel in tracked
    if rel.endswith(".html") and not rel.startswith(_FRONTEND_PREFIX)
  ]
  assert "hpcperfstats/site/lib/machine/templates/machine/test_login.html" in (
    html
  )
  missing = [
    rel
    for rel in html
    if not (_manifest_selects(rel) or _package_data_selects(rel))
  ]
  assert missing == []


def _packages_find_excludes(name: str) -> bool:
  """
  Return True when a ``packages.find`` exclude glob drops a package name.

  Setuptools matches each discovered dotted name with ``fnmatchcase``.

  Args:
    name (str): Dotted package name as namespace discovery yields it.

  Returns:
    bool: True when some exclude pattern matches the name.
  """
  data = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
  find = data["tool"]["setuptools"]["packages"]["find"]
  return any(fnmatch.fnmatchcase(name, pat) for pat in find["exclude"])


def test_packages_find_drops_frontend_node_modules():
  """Namespace discovery would ship the .py files some npm packages carry."""
  for name in (
    "hpcperfstats.site.frontend.node_modules",
    "hpcperfstats.site.frontend.node_modules.flatted.python",
    "hpcperfstats.site.frontend.node_modules.railroad-diagrams",
  ):
    assert _packages_find_excludes(name), name
  for name in (
    "hpcperfstats",
    "hpcperfstats.site.lib.machine",
    "hpcperfstats.site.hpcperfstats_site",
  ):
    assert not _packages_find_excludes(name), name


def test_manifest_html_rule_skips_frontend_sources_not_spa_export():
  assert not _manifest_selects(
    _FRONTEND_PREFIX + "node_modules/some-package/index.html"
  )
  assert _manifest_selects(
    "hpcperfstats/site/hpcperfstats_site/static/frontend/machine/index.html"
  )


def test_build_identity_json_ships_in_wheel():
  """The image writes build_identity.json into the checkout, then installs
  the package with ``pip install --no-deps .``; the pipeline imports
  ``hpcperfstats.site.build_identity`` from site-packages, so a wheel
  without the file logs ``boot_ready build=unknown`` (hpcperfstats01)."""
  assert _package_data_selects("hpcperfstats/site/build_identity.json")


def test_dockerfile_writes_build_identity_before_package_install():
  """Both the full and pipeline-refresh targets inherit hpcperfstats-base,
  so the write must precede the install inside that stage."""
  dockerfile = (_REPO / "services-conf" / "pipeline_web.Dockerfile").read_text(
    encoding="utf-8"
  )
  base = dockerfile.split("AS hpcperfstats-base", 1)[1].split("\nFROM ", 1)[0]
  write_idx = base.index("> hpcperfstats/site/build_identity.json")
  install_idx = base.index("pip install --no-cache-dir --no-deps .")
  assert write_idx < install_idx
  for target in ("hpcperfstats-pipeline-refresh", "hpcperfstats-full"):
    assert f"\nFROM hpcperfstats-base AS {target}\n" in dockerfile, target

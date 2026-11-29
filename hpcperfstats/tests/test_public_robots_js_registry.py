import shutil
import subprocess
from pathlib import Path

import pytest

from hpcperfstats.tests.public_robots_js_registry import (
  _JS_REL,
  _repo_root_from,
  format_public_robots_txt_body,
  load_public_robots_allow_prefixes,
)


def test_public_robots_js_registry_load_and_format():
  prefixes = load_public_robots_allow_prefixes()
  assert prefixes[0] == "/pub/"
  body = format_public_robots_txt_body(prefixes)
  assert body.split("\n")[0] == "User-agent: *"
  assert body.rstrip("\n").endswith("Disallow: /")
  for p in prefixes:
    assert f"Allow: {p}" in body


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_generate_robots_txt_script_writes_registry_body(tmp_path):
  """The build script's robots.txt is the body the web E2E tests expect."""
  script = _repo_root_from(Path(__file__).resolve()) / _JS_REL
  # Same relative layout the script resolves its target dir from.
  copy = tmp_path / "site" / "frontend" / "scripts" / script.name
  copy.parent.mkdir(parents=True)
  shutil.copy(script, copy)
  target = tmp_path / "site" / "hpcperfstats_site" / "static" / "frontend"
  target.mkdir(parents=True)
  subprocess.run(["node", str(copy)], check=True, capture_output=True)
  assert (target / "robots.txt").read_text(encoding="utf-8") == (
    format_public_robots_txt_body(load_public_robots_allow_prefixes())
  )

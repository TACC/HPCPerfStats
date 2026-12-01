"""Opt-in real build of the site_smoke image on the local web image.

Set ``HPCPERFSTATS_SMOKE_IMAGE_BUILD=1`` to run a real ``podman build`` of
``services-conf/site_smoke.Dockerfile`` FROM the local web image (the image
ID of ``HPCPERFSTATS_SMOKE_WEB_IMAGE``, default ``localhost/hpcperfstats``)
and launch Chromium inside the result. Skipped otherwise: the build
downloads Chromium and its apt dependencies.

Attributes:
  ROOT (Path): Git checkout root.
  ENABLED (bool): Whether the opt-in variable is set to 1.
  _CHROMIUM_PROBE (str): Python run inside the image to launch Chromium.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENABLED = os.environ.get("HPCPERFSTATS_SMOKE_IMAGE_BUILD", "") == "1"
_CHROMIUM_PROBE = (
  "from playwright.sync_api import sync_playwright\n"
  "with sync_playwright() as p:\n"
  "  b = p.chromium.launch()\n"
  "  page = b.new_page()\n"
  "  page.set_content('<h1>smoke</h1>')\n"
  "  print('h1=' + page.inner_text('h1'))\n"
  "  b.close()\n"
  "import jsonschema, sys\n"
  "print('prefix=' + sys.prefix)\n"
)

pytestmark = pytest.mark.skipif(
  not ENABLED or shutil.which("podman") is None,
  reason="opt-in: HPCPERFSTATS_SMOKE_IMAGE_BUILD=1 and podman",
)


def _podman(*args: str, timeout: int = 120) -> str:
  """Run podman and return stdout, failing the test on a non-zero exit.

  Args:
    *args (str): podman arguments.
    timeout (int): Seconds before the call is aborted.

  Returns:
    str: Stripped stdout.
  """
  result = subprocess.run(
    ["podman", *args], capture_output=True, text=True, timeout=timeout
  )
  assert result.returncode == 0, result.stderr[-4000:]
  return result.stdout.strip()


def test_site_smoke_image_builds_from_web_image_and_launches_chromium() -> None:
  ref = os.environ.get("HPCPERFSTATS_SMOKE_WEB_IMAGE", "localhost/hpcperfstats")
  web_image = _podman("image", "inspect", "--format", "{{.Id}}", ref)
  assert len(web_image) == 64
  tag = f"hpcperfstats-site-smoke:{web_image[:12]}"
  _podman(
    "build",
    "--pull=never",
    "--build-arg",
    f"WEB_IMAGE={web_image}",
    "-t",
    tag,
    "-f",
    str(ROOT / "services-conf" / "site_smoke.Dockerfile"),
    str(ROOT / "services-conf"),
    timeout=3600,
  )
  label = _podman(
    "image",
    "inspect",
    "--format",
    '{{index .Labels "hpcperfstats.web_image"}}',
    tag,
  )
  assert label == web_image
  out = _podman(
    "run",
    "--rm",
    "--entrypoint",
    "python3",
    tag,
    "-c",
    _CHROMIUM_PROBE,
    timeout=600,
  )
  assert "h1=smoke" in out
  assert "prefix=/opt/python3.14" in out

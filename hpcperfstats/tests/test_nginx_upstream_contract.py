"""nginx upstream contract: the single Django upstream is never marked down."""

import re
from pathlib import Path

_NGINX_CONF = (
  Path(__file__).resolve().parents[2] / "services-conf" / "nginx.conf"
)


def _upstream_servers(name):
  """``server`` directives of one upstream block in ``nginx.conf``."""
  text = _NGINX_CONF.read_text(encoding="utf-8")
  block = re.search(rf"^upstream {name} \{{\n(.*?)^\}}", text, re.M | re.S)
  assert block, f"upstream {name} not found"
  return re.findall(r"^\s*server\s+([^;]+);", block.group(1), re.M)


def test_single_django_upstream_is_never_marked_down():
  """Regression: hpcperfstats02 2026-12-16 every route 502'd for 10 s.

  One aborted gunicorn worker counted as a failed attempt; with the default
  ``max_fails=1`` nginx marked its only upstream down ("no live upstreams")
  although the gunicorn master replaces dead workers at once.
  """
  assert _upstream_servers("django_server") == ["web:8000 max_fails=0"]

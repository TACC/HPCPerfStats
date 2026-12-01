"""Every TLS context the repo builds pins a TLS 1.2 floor.

CodeQL ``py/insecure-protocol`` (alerts #55-#59) flags any
``ssl.create_default_context`` / ``ssl.SSLContext`` whose
``minimum_version`` is not set, since the context would otherwise accept
TLS 1.0/1.1 wherever the OpenSSL policy allows them.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = ("hpcperfstats", "tests", "scripts", "services-conf")
SKIP_PARTS = {"node_modules", "monitor", "__pycache__"}
FACTORIES = {"create_default_context", "SSLContext"}
ALLOWED_FLOORS = {"TLSv1_2", "TLSv1_3", "MAXIMUM_SUPPORTED"}


def _python_files():
  for top in SCAN_DIRS:
    for path in sorted((ROOT / top).rglob("*.py")):
      if not SKIP_PARTS & set(path.relative_to(ROOT).parts):
        yield path


def _is_ssl_attr(node: ast.AST, names: set[str]) -> bool:
  return (
    isinstance(node, ast.Attribute)
    and node.attr in names
    and isinstance(node.value, ast.Name)
    and node.value.id == "ssl"
  )


def _unpinned_contexts(tree: ast.AST) -> list[tuple[str, int]]:
  """Return ``(name, line)`` for each context with no TLS 1.2+ floor."""
  out = []
  for scope in ast.walk(tree):
    if not isinstance(scope, (ast.Module, ast.FunctionDef)):
      continue
    created, pinned = {}, set()
    for node in ast.walk(scope):
      if not isinstance(node, ast.Assign) or len(node.targets) != 1:
        continue
      target = node.targets[0]
      if (
        isinstance(target, ast.Name)
        and isinstance(node.value, ast.Call)
        and _is_ssl_attr(node.value.func, FACTORIES)
      ):
        created[target.id] = node.lineno
      elif (
        isinstance(target, ast.Attribute)
        and target.attr == "minimum_version"
        and isinstance(target.value, ast.Name)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr in ALLOWED_FLOORS
      ):
        pinned.add(target.value.id)
    out += [(n, line) for n, line in created.items() if n not in pinned]
  return sorted(set(out), key=lambda item: item[1])


def test_every_tls_context_sets_tls12_floor():
  missing = []
  for path in _python_files():
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = path.relative_to(ROOT)
    missing += [
      f"{rel}:{line} {name}" for name, line in _unpinned_contexts(tree)
    ]
  assert not missing, "set minimum_version = ssl.TLSVersion.TLSv1_2:\n" + (
    "\n".join(missing)
  )


def test_checker_flags_a_context_without_a_floor():
  bad = ast.parse(
    "import ssl\ndef f():\n  c = ssl.create_default_context()\n  return c\n"
  )
  good = ast.parse(
    "import ssl\ndef f():\n  c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\n"
    "  c.minimum_version = ssl.TLSVersion.TLSv1_2\n  return c\n"
  )
  assert _unpinned_contexts(bad) == [("c", 3)]
  assert _unpinned_contexts(good) == []

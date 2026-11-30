"""
Contract: no pipeline process loads both baked Codon runtimes.

The sync_timedb parse bake (``/opt/hpcperfstats/codon_parse``) and the
update_metrics bake (``/opt/hpcperfstats/codon_metrics``) each ship a
``libcodonrt.so`` with the same SONAME. Loaded into one process, the second
pyext binds to the first runtime's Boehm GC while its bridge registers threads
with a second copy, and concurrent kernel threads crash or hang. Each bridge
refuses the second runtime at load (boot-disabled path); this test keeps every
supervisord pipeline program, and the child processes they spawn, on one side
so production never reaches that guard.

The closure is an AST walk of ``hpcperfstats`` imports, function-local ones
included, so a lazy import that would load the other kernel at run time also
counts. ``_LAZY_EDGES`` lists the function-local imports that reach the other
bridge but only run on the other side's code path; the test checks each
reason still holds.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PARSE_BRIDGE = "hpcperfstats.dbload.lib.sync_timedb_codon_bridge"
PARSE_WORKER = "hpcperfstats.dbload.lib.codon_process_worker"
METRICS_BRIDGE = "hpcperfstats.analysis.metrics.lib.columnar.codon_bridge"
PARSE_SIDE = frozenset({PARSE_BRIDGE, PARSE_WORKER})
METRICS_SIDE = frozenset({METRICS_BRIDGE})

# Supervisord free-threaded programs and the processes they spawn.
PROGRAM_SIDES = {
  "hpcperfstats.listend": "parse",
  "hpcperfstats.dbload.sync_timedb": "parse",
  "hpcperfstats.dbload.ingest_coverage_sweeper": None,
  "hpcperfstats.analysis.metrics.update_metrics": "metrics",
}
CHILD_SIDES = {
  PARSE_WORKER: "parse",
  "hpcperfstats.analysis.metrics.lib.prewarm_process_pool": "metrics",
}

# (importer, imported): the public EF Bokeh histogram is built only by
# ``refresh_public_expansion_factor_artifacts*``, which update_metrics runs;
# sync_timedb / listend reach public_metrics_artifacts for cache invalidation.
_LAZY_EDGES = frozenset(
  {
    (
      "hpcperfstats.site.lib.machine.public_metrics_artifacts",
      "hpcperfstats.site.lib.machine.public_metrics_bokeh",
    ),
  }
)


def _module_file(mod: str) -> Path | None:
  base = REPO.joinpath(*mod.split("."))
  for cand in (base / "__init__.py", base.with_suffix(".py")):
    if cand.is_file():
      return cand
  return None


def _imports(mod: str) -> set[str]:
  path = _module_file(mod)
  if path is None:
    return set()
  pkg = mod if path.name == "__init__.py" else mod.rpartition(".")[0]
  names: set[str] = set()
  for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
    if isinstance(node, ast.Import):
      names.update(a.name for a in node.names)
    elif isinstance(node, ast.ImportFrom):
      base = node.module or ""
      if node.level:
        parts = pkg.split(".")[: len(pkg.split(".")) - (node.level - 1)]
        base = ".".join(parts + ([base] if base else []))
      names.add(base)
      names.update(f"{base}.{a.name}" for a in node.names)
  out: set[str] = set()
  for name in names:
    if not name.startswith("hpcperfstats"):
      continue
    parts = name.split(".")
    out.update(
      ".".join(parts[:i])
      for i in range(1, len(parts) + 1)
      if _module_file(".".join(parts[:i]))
    )
  return out


def _closure(root: str) -> set[str]:
  seen: set[str] = set()
  stack = [root]
  while stack:
    mod = stack.pop()
    if mod in seen:
      continue
    seen.add(mod)
    stack.extend(d for d in _imports(mod) if (mod, d) not in _LAZY_EDGES)
  return seen


def _side(closure: set[str]) -> str | None:
  parse = bool(closure & PARSE_SIDE)
  metrics = bool(closure & METRICS_SIDE)
  assert not (parse and metrics)
  return "parse" if parse else "metrics" if metrics else None


def test_program_list_matches_supervisord():
  conf = (REPO / "services-conf" / "supervisord.conf").read_text()
  hits = re.findall(
    r"/opt/python3\.14t/bin/python (?:-m ([\w.]+)|/home/hpcperfstats/(\S+)\.py)",
    conf,
  )
  found = {mod or path.replace("/", ".") for mod, path in hits}
  assert found == set(PROGRAM_SIDES)


def test_child_process_entries_are_still_spawned_this_way():
  bridge = REPO / "hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py"
  assert f'"-m", "{PARSE_WORKER}"' in bridge.read_text()
  pool = REPO / "hpcperfstats/analysis/metrics/lib/prewarm_process_pool.py"
  assert "def _child_initializer(" in pool.read_text()


def test_lazy_edges_stay_function_local_and_other_side_only():
  for importer, imported in _LAZY_EDGES:
    tree = ast.parse(_module_file(importer).read_text(encoding="utf-8"))
    top = {n.module for n in tree.body if isinstance(n, ast.ImportFrom)} | {
      a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names
    }
    assert imported not in top, f"{importer} imports {imported} at top level"
  callers = {
    str(p.relative_to(REPO))
    for p in (REPO / "hpcperfstats").rglob("*.py")
    if "/tests/" not in str(p)
    and "refresh_public_expansion_factor_artifacts" in p.read_text()
  }
  assert callers == {
    "hpcperfstats/analysis/metrics/update_metrics.py",
    "hpcperfstats/site/lib/machine/public_metrics_artifacts.py",
    "hpcperfstats/site/lib/machine/public_metrics_bokeh.py",
  }


def test_no_pipeline_process_loads_both_codon_runtimes():
  got = {mod: _side(_closure(mod)) for mod in {**PROGRAM_SIDES, **CHILD_SIDES}}
  assert got == {**PROGRAM_SIDES, **CHILD_SIDES}

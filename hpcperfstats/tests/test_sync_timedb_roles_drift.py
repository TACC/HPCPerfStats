"""Drift tests: thread role and day_close stage call sites vs the constants.

Every place sync_timedb code names a thread role (``set_thread_role``,
``note_thread_start``, ``thread_role=``, ``thread_name_prefix=``, thread and
writer ``name=``, process titles, ``set_log_role``) and every day_close stage
call site (``_stage_mark``, ``_stage_enter``, ``_stage_exit``) must use a name
from ``sync_timedb_roles``. The scan covers the sync_timedb modules plus the
four shared libraries that set roles of their own; those libraries keep their
literals (``EXTERNAL_THREAD_ROLES``) and never import the roles module.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

from hpcperfstats.dbload.lib import sync_timedb_roles as roles

_LIB = Path(roles.__file__).resolve().parent
_DBLOAD = _LIB.parent
_SHARED = tuple(
  _LIB / n
  for n in (
    "zstd_cli.py",
    "print_utils.py",
    "multiprocessing_pool_health.py",
    "process_title.py",
  )
)
_QO = _LIB / "sync_timedb_queue_orchestrator.py"

# Role call sites that take the role as a parameter: the pool, executor
# and writer classes pass the role their constructor got (the constructor
# call sites are scanned), and the helpers forward their argument.
_DYNAMIC_ROLE_SITES = {
  ("daemon_telemetry.py", "set_thread_role"),
  ("daemon_telemetry.py", "note_thread_start"),
  ("sync_timedb_queue_orchestrator.py", "_spawn"),
  ("sync_timedb_session_executor.py", "__init__"),
  ("sync_timedb_session_executor.py", "_run_task"),
  ("sync_timedb_session_executor.py", "_run"),
  ("sync_timedb_session_executor.py", "create_sync_timedb_thread_pool"),
  ("sync_timedb_session_executor.py", "iter_bounded_thread_pool"),
  ("sync_timedb_session_executor.py", "_task"),
  ("sync_timedb_write_behind.py", "start"),
  ("sync_timedb_write_behind.py", "_main"),
  ("process_title.py", "set_daemon_thread_title"),
  ("process_title.py", "_sync_log_role_from_daemon_process"),
  ("process_title.py", "set_daemon_process_title"),
  ("process_title.py", "set_script_process_title"),
  ("process_title.py", "apply_pool_worker_process_title"),
}
_ROLE_CALLS = ("set_thread_role", "note_thread_start", "set_log_role")
_ROLE_KEYWORDS = ("thread_role", "thread_name_prefix", "role")
_NAME_KEYWORD_CALLS = ("Thread", "WriteBehindWriter")
_STAGE_LOG_RE = re.compile(
  r"day_close stage_(?:enter|exit)\b[^\"]*?stage=(\w+)"
)


@dataclass(frozen=True)
class RoleSite:
  """One role naming site: literal value or a dynamic expression."""

  path: str
  func: str
  value: str | None
  fstring_prefix: str | None = None


def _sync_timedb_paths() -> list[Path]:
  paths = sorted(_DBLOAD.glob("sync_timedb*.py"))
  paths += sorted(_LIB.glob("sync_timedb*.py"))
  paths += sorted(_LIB.glob("daemon_*.py"))
  return [p for p in paths if p.name != "sync_timedb_roles.py"]


def _call_name(node: ast.Call) -> str:
  fn = node.func
  if isinstance(fn, ast.Attribute):
    return fn.attr
  return fn.id if isinstance(fn, ast.Name) else ""


def _module_str_constants(tree: ast.Module) -> dict[str, str]:
  out: dict[str, str] = {}
  for node in tree.body:
    if (
      isinstance(node, ast.Assign)
      and len(node.targets) == 1
      and isinstance(node.targets[0], ast.Name)
      and isinstance(node.value, ast.Constant)
      and isinstance(node.value.value, str)
    ):
      out[node.targets[0].id] = node.value.value
  return out


def _role_sites(path: Path) -> list[RoleSite]:
  """Every role-naming expression in ``path`` with its enclosing function."""
  tree = ast.parse(path.read_text(encoding="utf-8"))
  consts = _module_str_constants(tree)
  sites: list[RoleSite] = []

  def _site(expr: ast.expr, func: str) -> RoleSite:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
      return RoleSite(path.name, func, expr.value)
    if isinstance(expr, ast.Name) and expr.id in consts:
      return RoleSite(path.name, func, consts[expr.id])
    if (
      isinstance(expr, ast.JoinedStr)
      and expr.values
      and isinstance(expr.values[0], ast.Constant)
    ):
      return RoleSite(path.name, func, None, str(expr.values[0].value))
    return RoleSite(path.name, func, None)

  def _visit(node: ast.AST, func: str) -> None:
    for child in ast.iter_child_nodes(node):
      name = func
      if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
        name = child.name
      if isinstance(child, ast.Call):
        call = _call_name(child)
        if call in _ROLE_CALLS and child.args:
          sites.append(_site(child.args[0], name))
        for kw in child.keywords:
          if kw.arg in _ROLE_KEYWORDS or (
            kw.arg == "name" and call in _NAME_KEYWORD_CALLS
          ):
            if kw.arg == "role" and call not in (
              "set_daemon_thread_title",
              "set_daemon_process_title",
              "format_daemon_thread_title",
            ):
              continue
            sites.append(_site(kw.value, name))
      _visit(child, name)

  _visit(tree, "<module>")
  return sites


def _scan(paths: list[Path]) -> list[RoleSite]:
  return [s for p in paths for s in _role_sites(p)]


def test_sync_timedb_role_literals_are_listed_roles():
  """Every literal role in sync_timedb code is in SYNC_TIMEDB_THREAD_ROLES."""
  literals = {s.value for s in _scan(_sync_timedb_paths()) if s.value}
  assert literals - set(roles.SYNC_TIMEDB_THREAD_ROLES) == set()


def test_every_listed_role_has_a_call_site():
  """Each SYNC_TIMEDB_THREAD_ROLES entry is named at a role call site."""
  paths = _sync_timedb_paths()
  sites = _scan(paths)
  literals = {s.value for s in sites if s.value}
  prefixes = {s.fstring_prefix for s in sites if s.fstring_prefix}
  src = "\n".join(p.read_text(encoding="utf-8") for p in paths)
  for role in roles.SYNC_TIMEDB_THREAD_ROLES:
    if role in literals:
      continue
    prefix = next((p for p in prefixes if role.startswith(p)), None)
    assert prefix is not None, role
    assert f'"{role.removeprefix(prefix)}"' in src, role


def test_dynamic_role_sites_are_known_pass_throughs():
  """A role from a variable is only allowed at a known forwarding site."""
  dynamic = {
    (s.path, s.func)
    for s in _scan([*_sync_timedb_paths(), *_SHARED])
    if s.value is None and s.fstring_prefix is None
  }
  assert dynamic - _DYNAMIC_ROLE_SITES == set()


def test_shared_library_roles_are_external_roles():
  """The four shared libraries set the external roles (and main) only."""
  literals = {s.value for s in _scan(list(_SHARED)) if s.value}
  allowed = set(roles.EXTERNAL_THREAD_ROLES) | {"main"}
  assert literals - allowed == set()
  assert set(roles.EXTERNAL_THREAD_ROLES) - literals == set()


def test_shared_libraries_do_not_import_the_roles_module():
  """Shared libraries keep literals: no roles (or liveness) import."""
  for path in _SHARED:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
      if isinstance(node, ast.ImportFrom):
        names = [node.module or "", *(a.name for a in node.names)]
      elif isinstance(node, ast.Import):
        names = [a.name for a in node.names]
      else:
        continue
      assert not any(
        n.endswith(("sync_timedb_roles", "sync_timedb_liveness")) for n in names
      ), (path.name, names)


def test_sync_timedb_threads_take_their_role_through_set_thread_role():
  """No sync_timedb module titles a thread itself, so every role logs E2."""
  for path in _sync_timedb_paths():
    if path.name == "daemon_telemetry.py":
      continue
    tree = ast.parse(path.read_text(encoding="utf-8"))
    calls = [
      n
      for n in ast.walk(tree)
      if isinstance(n, ast.Call)
      and _call_name(n) in ("set_daemon_thread_title", "set_log_role")
    ]
    assert calls == [], path.name


def _stage_call_args() -> list[tuple[str, ast.expr]]:
  tree = ast.parse(_QO.read_text(encoding="utf-8"))
  out: list[tuple[str, ast.expr]] = []

  def _visit(node: ast.AST, func: str) -> None:
    for child in ast.iter_child_nodes(node):
      name = (
        child.name
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
        else func
      )
      if isinstance(child, ast.Call):
        call = _call_name(child)
        if call == "_stage_mark" and len(child.args) >= 2:
          out.append((name, child.args[1]))
        elif call in ("_stage_enter", "_stage_exit", "stage_exit") and (
          child.args
        ):
          out.append((name, child.args[0]))
      _visit(child, name)

  _visit(tree, "<module>")
  return out


def test_day_close_stage_call_sites_use_listed_stages():
  """_stage_mark / _stage_enter / _stage_exit pass DAY_CLOSE_STAGES literals."""
  stages = set(roles.DAY_CLOSE_STAGES)
  seen: set[str] = set()
  for func, arg in _stage_call_args():
    if func == "_stage_enter":
      # The nested enter logger forwards its literal-checked argument.
      assert isinstance(arg, ast.Name), ast.unparse(arg)
      continue
    assert isinstance(arg, ast.Constant), (func, ast.unparse(arg))
    assert arg.value in stages, (func, arg.value)
    seen.add(arg.value)
  assert seen == stages


def test_stage_log_literals_use_listed_stages():
  """Every literal ``stage_enter`` / ``stage_exit ... stage=`` names a stage."""
  for path in _sync_timedb_paths():
    for stage in _STAGE_LOG_RE.findall(path.read_text(encoding="utf-8")):
      assert stage in roles.DAY_CLOSE_STAGES, (path.name, stage)

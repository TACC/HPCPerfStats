"""Unit tests for the sync_timedb thread role and day_close stage constants."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from hpcperfstats.dbload.lib import sync_timedb_roles as roles

_LIB_DIR = Path(roles.__file__).resolve().parent
_DBLOAD_DIR = _LIB_DIR.parent

# Pipeline order from the day_close job (stage_enter / stage_exit names).
_EXPECTED_STAGE_ORDER = (
  "migrate_legacy_gz",
  "complete_check",
  "disk_remaining_raw",
  "pre_seal_verify",
  "wait_on_ingest",
  "reconcile_merge",
  "dedupe",
  "no_tar_handoff",
  "raw_delete_pre_seal",
  "seal",
  "post_seal_verify",
  "raw_delete",
  "tar_drop",
)


def _source(*paths: Path) -> str:
  return "\n".join(p.read_text(encoding="utf-8") for p in paths)


def _sync_timedb_sources() -> str:
  paths = sorted(_DBLOAD_DIR.glob("sync_timedb*.py"))
  paths += sorted(_LIB_DIR.glob("sync_timedb*.py"))
  return _source(*(p for p in paths if p.name != "sync_timedb_roles.py"))


def test_role_and_stage_tuples_are_unique_str_tuples():
  for name in (
    "SYNC_TIMEDB_THREAD_ROLES",
    "EXTERNAL_THREAD_ROLES",
    "DAY_CLOSE_STAGES",
  ):
    value = getattr(roles, name)
    assert isinstance(value, tuple), name
    assert value, name
    assert all(isinstance(v, str) and v == v.strip() and v for v in value)
    assert len(value) == len(set(value)), f"duplicate entry in {name}"
  assert not set(roles.SYNC_TIMEDB_THREAD_ROLES) & set(
    roles.EXTERNAL_THREAD_ROLES
  )


def test_role_names_are_kebab_case_and_stage_names_snake_case():
  kebab = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9_]+)*")
  for role in roles.SYNC_TIMEDB_THREAD_ROLES + roles.EXTERNAL_THREAD_ROLES:
    assert kebab.fullmatch(role), role
  for stage in roles.DAY_CLOSE_STAGES:
    assert re.fullmatch(r"[a-z]+(_[a-z]+)*", stage), stage


def test_day_close_stage_order():
  assert roles.DAY_CLOSE_STAGES == _EXPECTED_STAGE_ORDER
  qo = _source(_LIB_DIR / "sync_timedb_queue_orchestrator.py")
  for stage in roles.DAY_CLOSE_STAGES:
    assert stage in qo, f"stage {stage} not in the orchestrator"


def test_every_listed_role_is_set_in_sync_timedb_code():
  """Each internal role exists as a literal (or its writer kind) in code."""
  src = _sync_timedb_sources()
  for role in roles.SYNC_TIMEDB_THREAD_ROLES:
    if role.startswith("sidecar-persist-"):
      assert 'f"sidecar-persist-{kind}"' in src
      assert f'"{role.removeprefix("sidecar-persist-")}"' in src, role
    else:
      assert f'"{role}"' in src, role


def test_external_roles_live_in_shared_libraries():
  shared = _source(
    _LIB_DIR / "zstd_cli.py",
    _LIB_DIR / "print_utils.py",
    _LIB_DIR / "multiprocessing_pool_health.py",
    _LIB_DIR / "process_title.py",
  )
  for role in roles.EXTERNAL_THREAD_ROLES:
    assert f'"{role}"' in shared, role
  assert "sync_timedb_roles" not in shared


def test_roles_module_imports_stdlib_only():
  tree = ast.parse(Path(roles.__file__).read_text(encoding="utf-8"))
  for node in ast.walk(tree):
    if isinstance(node, ast.Import):
      names = [a.name for a in node.names]
    elif isinstance(node, ast.ImportFrom):
      names = [node.module or ""]
    else:
      continue
    for name in names:
      top = name.split(".")[0]
      assert top in sys.stdlib_module_names or top == "__future__", name

"""The pipeline E2E browser-phase seed stores a Performance rank.

``tests/run_pipeline_e2e_workflow.sh`` seeds ``job_data`` row
``pipeline_e2e_j01`` (ended two hours ago) with a ``manage.py shell -c`` one
liner before the site smoke self-test. That job is inside the
``PERF-RANK-COVERAGE`` window, and no rank writer runs before the self-test
(the pipeline service starts later), so the seed itself must call the
canonical writer ``refresh_job_performance_rank`` or the check fails with
``0 of 1 jobs ... have a stored Performance rank``. These tests run the seed
Python from the script against recording fakes, with no database.
"""

from __future__ import annotations

import ast
import builtins
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / "tests" / "run_pipeline_e2e_workflow.sh"
RANK_MODULE = (
  REPO / "hpcperfstats" / "site" / "lib" / "machine" / "job_list_performance.py"
)
RANK_MODULE_NAME = "hpcperfstats.site.lib.machine.job_list_performance"
MODELS_MODULE_NAME = "hpcperfstats.site.lib.machine.models"
SEED_JID = "pipeline_e2e_j01"
FAKE_NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)
_SEED_RE = re.compile(r'manage\.py shell -c \\"(?P<code>.+?)\\""\s*$')


def _seed_code() -> str:
  """Return the Python the browser-phase seed passes to ``manage.py shell``.

  Returns:
    str: The ``-c`` argument of the one seed line that names ``SEED_JID``.
  """
  hits = [
    m.group("code")
    for line in WORKFLOW.read_text(encoding="utf-8").splitlines()
    if SEED_JID in line and (m := _SEED_RE.search(line))
  ]
  assert len(hits) == 1, f"expected one seed command for {SEED_JID}: {hits}"
  return hits[0]


def _run_seed(code: str) -> list[tuple[str, Any]]:
  """Execute the seed Python with recording fakes for Django and the models.

  Args:
    code (str): Seed Python from ``_seed_code``.

  Returns:
    list[tuple[str, Any]]: Job and rank writes in call order, as
      ``(name, argument)``.
  """
  calls: list[tuple[str, Any]] = []

  def update_or_create(**kwargs: Any) -> tuple[None, bool]:
    calls.append(("job_data.update_or_create", kwargs))
    return None, True

  fakes = {
    "django.utils": SimpleNamespace(
      timezone=SimpleNamespace(now=lambda: FAKE_NOW)
    ),
    MODELS_MODULE_NAME: SimpleNamespace(
      ApiKey=SimpleNamespace(
        hash_raw_key=lambda raw: "hash",
        objects=SimpleNamespace(update_or_create=lambda **kw: (None, True)),
      ),
      job_data=SimpleNamespace(
        objects=SimpleNamespace(update_or_create=update_or_create)
      ),
    ),
    RANK_MODULE_NAME: SimpleNamespace(
      refresh_job_performance_rank=lambda jids, **kw: calls.append(
        ("refresh_job_performance_rank", list(jids))
      )
    ),
  }
  real_import = builtins.__import__

  def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
    return fakes[name] if name in fakes else real_import(name, *args, **kwargs)

  env = {"__builtins__": {**vars(builtins), "__import__": fake_import}}
  exec(compile(code, str(WORKFLOW), "exec"), env)
  return calls


def test_seed_ranks_the_seeded_job_after_writing_it() -> None:
  """The seed writes the job, then stores its rank for that same jid."""
  calls = _run_seed(_seed_code())
  assert [name for name, _ in calls] == [
    "job_data.update_or_create",
    "refresh_job_performance_rank",
  ]
  seeded = calls[0][1]
  assert seeded["jid"] == SEED_JID
  assert calls[1][1] == [SEED_JID]
  assert seeded["defaults"]["end_time"] <= FAKE_NOW - timedelta(hours=2), (
    "the seeded job must end inside the graded PERF-RANK-COVERAGE window"
  )


def test_seed_imports_the_canonical_rank_writer() -> None:
  """The seed imports a real top-level def of the rank module."""
  tree = ast.parse(RANK_MODULE.read_text(encoding="utf-8"))
  defs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
  assert "refresh_job_performance_rank" in defs
  assert (
    f"from {RANK_MODULE_NAME} import refresh_job_performance_rank"
    in _seed_code()
  )

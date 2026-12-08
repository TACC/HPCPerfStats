"""Regression: both image interpreters load psycopg's C implementation.

hpcperfstats04 2026-12-08 (image 30000d90): ``psycopg 3.3.9 impl python`` in
``/opt/python3.14t``. PyPI has no cp314t psycopg-binary wheel and
``project.dependencies`` pins plain ``psycopg``, so the pipeline fell back to
the ctypes libpq wrapper and the update_metrics COPY loop cost about
500-800 s per 256-host job. python-build now compiles psycopg-c (same
version as the psycopg pin) for both ABIs and fails the build unless
``psycopg.pq.__impl__ == "c"``; the runtime stage keeps only libpq5.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from hpcperfstats.tests.test_dockerfile_mkl_source_stack import (
  _run_instructions,
)
from hpcperfstats.tests.test_dockerfile_python_deps_cache import (
  _stage_body as _stage_of,
)

ROOT = Path(__file__).resolve().parents[2]


def _stage_body(stage_name: str) -> str:
  return _stage_of(
    (ROOT / "services-conf" / "pipeline_web.Dockerfile").read_text(),
    stage_name,
  )


def _psycopg_c_run() -> str:
  build = _stage_body("python-build")
  runs = [r for r in _run_instructions(build) if "psycopg-c" in r]
  assert len(runs) == 1, runs
  return runs[0]


def test_python_build_compiles_psycopg_c_for_both_abis():
  run = _psycopg_c_run()
  assert "libpq-dev" in run
  # Pin derived from the project psycopg pin, never a second literal.
  assert "/tmp/requirements-rest.txt" in run
  assert re.search(r"psycopg-c==\d", run) is None
  for py in (
    "python3 -m pip install",
    "/opt/python3.14t/bin/python3.14t -m pip",
  ):
    assert py in run, py
  assert run.count("--no-binary psycopg-c") == 2


def test_python_build_fails_unless_both_abis_load_the_c_impl():
  run = _psycopg_c_run()
  checks = [ln for ln in run.splitlines() if "-W error::RuntimeWarning" in ln]
  assert len(checks) == 2, checks
  for ln in checks:
    assert 'psycopg.pq.__impl__ == \\"c\\"' in ln, ln
    assert "psycopg.pq.version()" in ln, ln
  ft = [ln for ln in checks if "python3.14t" in ln]
  assert len(ft) == 1 and "sys._is_gil_enabled() is False" in ft[0]


def test_psycopg_c_layer_follows_rest_wheels_and_precedes_prune():
  build = _stage_body("python-build")
  ft_rest = build.index("# 7) Free-threaded rest wheels")
  psycopg_c = build.index(_psycopg_c_run())
  prune = build.index("meson meson-python ninja versioneer")
  assert ft_rest < psycopg_c < prune


def test_runtime_keeps_libpq5_without_dev_headers_and_checks_c_impl():
  base = _stage_body("hpcperfstats-base")
  assert "libpq5" in base
  assert "libpq-dev" not in base
  runtime_check = [
    r for r in _run_instructions(base) if "psycopg.pq.__impl__" in r
  ]
  assert len(runtime_check) == 1, runtime_check
  assert "/usr/local/bin/python3" in runtime_check[0]
  assert "/opt/python3.14t/bin/python3.14t" in runtime_check[0]


def test_pyproject_psycopg_pins_agree_and_host_stays_wheel_only():
  proj = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
  deps = [d for d in proj["dependencies"] if d.startswith("psycopg")]
  assert deps == [deps[0]] and re.fullmatch(r"psycopg==\S+", deps[0]), deps
  test_pin = [
    d for d in proj["optional-dependencies"]["test"] if d.startswith("psycopg")
  ]
  assert test_pin == [deps[0].replace("psycopg==", "psycopg[binary]==")]

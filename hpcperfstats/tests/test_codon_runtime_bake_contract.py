"""Regression: Codon pyext is built in Dockerfile codon-build and shipped with $ORIGIN runtime."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_BUILD = _REPO / "hpcperfstats" / "dbload" / "codon" / "build_codon_ext.sh"
_DOCKERFILE = _REPO / "services-conf" / "pipeline_web.Dockerfile"
_GITIGNORE = _REPO / ".gitignore"


def _stage_body(dockerfile: str, stage_name: str) -> str:
  match = re.search(
    rf"^FROM .* AS {re.escape(stage_name)}\s*\n(.*?)(?=^FROM |\Z)",
    dockerfile,
    flags=re.MULTILINE | re.DOTALL,
  )
  assert match, f"{stage_name} stage not found in Dockerfile"
  return match.group(1)


def test_build_script_is_in_image_only_no_podman_host_bake() -> None:
  text = _BUILD.read_text(encoding="utf-8")
  assert "libcodonrt.so" in text
  assert "libomp.so" in text
  assert "patchelf" in text
  assert '-L"${CODON_RUNTIME}" -lcodonrt' in text
  assert "patchelf --set-rpath '$ORIGIN/../codon_runtime'" in text
  assert "podman" not in text
  assert "codon_parse_image" not in text
  assert "Py_MOD_GIL_NOT_USED" in text or "GIL_NOT_USED" in text
  assert "codon_pyext_314t_gil_off=pass" in text
  assert "simd_insn_count zmm=" in text
  assert "grep -A1 -E" in text
  assert "target-cpu|tune-cpu" in text
  # Smoke must not put a Codon install tree on LD_LIBRARY_PATH.
  smoke = text.split("FT 3.14t import+fingerprint smoke")[1].split(
    "codon_pyext_314t=pass"
  )[0]
  assert 'LD_LIBRARY_PATH="/opt/zlib-ng/lib:/opt/python3.14t/lib"' in smoke
  assert "/opt/codon/lib" not in smoke
  assert "sys._is_gil_enabled()" in smoke or "_is_gil_enabled" in smoke


def test_bake_gates_parsed_host_rows_export_and_file_session() -> None:
  """RC-0: the bake must prove the kernel's pre-collapse count on both paths.

  Host tests run fakes, so only the in-image smoke reaches the real slot bank
  and ``parse_stats_file_codon_next_c`` store.
  """
  text = _BUILD.read_text(encoding="utf-8")
  assert "missing_export codon_host_parsed_n_c" in text
  smoke = text.split("FT 3.14t import+fingerprint smoke")[1].split(
    'echo "codon_pyext_314t=pass"'
  )[0]
  assert 'empty_result["parsed_host_rows"] == 0' in smoke
  assert 'result["parsed_host_rows"] == codon_fp[0]' in smoke
  assert "parse_stats_file_codon_open(" in smoke
  assert "parse_stats_file_codon_next(" in smoke
  assert "file_parsed == codon_fp[0]" in smoke
  assert "codon_pyext_314t_parsed_host_rows=pass" in smoke


def test_dockerfile_codon_build_stage_copies_to_runtime() -> None:
  text = _DOCKERFILE.read_text(encoding="utf-8")
  codon = _stage_body(text, "codon-build")
  assert "FROM python-build AS codon-build" in text or "AS codon-build" in text
  assert "CODON_VERSION=0.20.8" in codon
  assert "CODON_TARBALL_SHA256=" in codon
  assert "sha256sum -c" in codon
  assert "build_codon_ext.sh" in codon
  assert "CODON_OUT=/opt/hpcperfstats/codon_parse" in codon
  assert "--mcpu=native" in _BUILD.read_text(encoding="utf-8")
  assert "flto=thin" in _BUILD.read_text(encoding="utf-8")
  base = _stage_body(text, "hpcperfstats-base")
  assert "COPY --from=codon-build /opt/hpcperfstats/codon_parse" in base
  assert "HPCPERFSTATS_CODON_CACHEBUST" in base
  assert "COPY --from=codon-build /opt/hpcperfstats/codon_runtime" in base
  assert "test -f /opt/hpcperfstats/codon_runtime/libcodonrt.so" in base
  assert "codon_parse_image" not in text
  assert "build_codon_ext_in_pipeline.sh" not in text


def test_rebuild_helper_passes_codon_cachebust_build_arg() -> None:
  helpers = (
    _REPO / "scripts" / "lib" / "compose_frontend_helpers.sh"
  ).read_text(encoding="utf-8")
  assert "HPCPERFSTATS_CODON_CACHEBUST" in helpers
  assert "--build-arg" in helpers


def test_versioned_shared_object_sonames_are_gitignored() -> None:
  """*.so alone misses libgcc_s.so.1 / libgfortran.so.5."""
  gi = _GITIGNORE.read_text(encoding="utf-8")
  assert "*.so.*" in gi
  assert "!hpcperfstats/dbload/codon/*.sh" in gi
  assert "codon_parse_image" not in gi
  samples = (
    _REPO / "hpcperfstats" / "dbload" / "codon" / "hpcperfstats_codon_parse.so",
    _REPO / "libgcc_s.so.1",
    _REPO / "libgfortran.so.5",
  )
  for path in samples:
    proc = subprocess.run(
      ["git", "check-ignore", "-q", str(path)],
      cwd=_REPO,
      check=False,
    )
    assert proc.returncode == 0, f"expected ignore for {path}"
  proc_build = subprocess.run(
    ["git", "check-ignore", "-q", str(_BUILD)],
    cwd=_REPO,
    check=False,
  )
  assert proc_build.returncode == 1, "in-image build script must be trackable"


def test_codon_experiment_scripts_default_codon_home_to_image_pin() -> None:
  """Host CODON_HOME default follows the Dockerfile CODON_VERSION pin."""
  pin = re.search(
    r"^ENV CODON_VERSION=([0-9.]+)",
    _DOCKERFILE.read_text(encoding="utf-8"),
    flags=re.MULTILINE,
  )
  assert pin, "CODON_VERSION pin not found in Dockerfile"
  experiments = _REPO / "tests" / "experiments" / "codon"
  for name in (
    "run_codon_ab_baseline.sh",
    "run_sync_timedb_compile_inventory.sh",
  ):
    text = (experiments / name).read_text(encoding="utf-8")
    assert not re.search(r"codon-\d", text), f"{name} hardcodes a version"
    block = re.search(
      r"^CODON_VERSION=.*?\n(?:  .*\n)*CODON_HOME=.*\n",
      text,
      flags=re.MULTILINE,
    )
    assert block, f"{name} lacks the CODON_VERSION/CODON_HOME block"
    out = subprocess.run(
      ["bash", "-c", block.group(0) + 'printf %s "$CODON_HOME"'],
      env={"GIT_ROOT": str(_REPO), "USER": "u", "PATH": "/usr/bin:/bin"},
      capture_output=True,
      text=True,
      check=True,
    ).stdout
    assert out == f"/data/user/u/codon-{pin.group(1)}", name


_METRICS_BUILD = (
  _REPO
  / "hpcperfstats"
  / "analysis"
  / "metrics"
  / "codon"
  / "build_codon_metrics_ext.sh"
)
_RUNTIME_LIBS = (
  "libcodonrt.so",
  "libomp.so",
  "libgcc_s.so.1",
  "libgfortran.so.5",
  "libquadmath.so.0",
)


def test_both_bakes_share_one_codon_runtime_directory() -> None:
  """Both kernels link one runtime copy, so a process loading both maps one
  ``libcodonrt`` (one Boehm GC) and one ``libomp``."""
  for build in (_BUILD, _METRICS_BUILD):
    text = build.read_text(encoding="utf-8")
    assert 'CODON_RUNTIME="$(dirname "${CODON_OUT}")/codon_runtime"' in text
    assert '"${CODON_RUNTIME}/${_rt}"' in text, build
    assert '"${CODON_OUT}/${_rt}"' not in text, build
    assert "-Wl,-rpath,'$ORIGIN:$ORIGIN/../codon_runtime'" in text, build
    assert '-L"${CODON_RUNTIME}" -lcodonrt -lomp' in text, build
    assert "--set-rpath '$ORIGIN/../codon_runtime' " in text, build
    for lib in _RUNTIME_LIBS:
      assert lib in text, (build, lib)
  codon = _stage_body(_DOCKERFILE.read_text(encoding="utf-8"), "codon-build")
  for lib in _RUNTIME_LIBS:
    assert f"test -f /opt/hpcperfstats/codon_runtime/{lib}" in codon
  for bake in ("codon_parse", "codon_metrics"):
    assert f"test ! -e /opt/hpcperfstats/{bake}/libcodonrt.so" in codon


def test_bridges_load_the_shared_runtime_directory() -> None:
  """Thread registration and the libomp deep-bind use the same files the
  pyexts link, for both bridges and the parse worker's Boehm census.
  """
  from hpcperfstats.analysis.metrics.lib.columnar import codon_bridge
  from hpcperfstats.dbload.lib import (
    codon_process_worker,
    sync_timedb_codon_bridge as parse,
  )

  shared = "/opt/hpcperfstats/codon_runtime"
  assert shared == parse.CODON_RUNTIME_DIR
  assert shared == codon_process_worker.CODON_RUNTIME_DIR
  metrics_runtime = Path(codon_bridge.CODON_METRICS_DIR).parent / (
    codon_bridge.CODON_RUNTIME_DIRNAME
  )
  assert str(metrics_runtime) == shared
  assert parse._deepbind_codon_libomp.__defaults__ == (shared,)

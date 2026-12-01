"""The SPA hot deploy refreshes the proxy's CSP Report-Only header.

``proxy_entrypoint.sh`` builds the Report-Only include from the served HTML
at start only, so ``scripts/rebuild_frontend.sh`` (which never restarts the
proxy) left it stale: false reports and an EDGE-HEADERS smoke failure. The
entrypoint's ``--refresh-csp`` mode rewrites and validates the includes and
reloads nginx; the deploy helper calls it, or says to restart the proxy when
the running image predates the mode.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from hpcperfstats.site.lib.spa_csp_meta import build_nginx_csp_include

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENTRY = _REPO_ROOT / "services-conf" / "proxy_entrypoint.sh"
_HELPERS = _REPO_ROOT / "scripts" / "lib" / "compose_frontend_helpers.sh"


def _stub(bin_dir: Path, name: str, body: str) -> None:
  path = bin_dir / name
  path.write_text("#!/bin/sh\n" + body)
  path.chmod(0o755)


def _refresh(tmp_path: Path, includes_ok: bool = True):
  """Run the real entrypoint in --refresh-csp mode against stub tools."""
  out_dir, bin_dir, log = (
    tmp_path / "etc-nginx",
    tmp_path / "bin",
    tmp_path / "log",
  )
  out_dir.mkdir()
  bin_dir.mkdir()
  ro = build_nginx_csp_include(report_only=True).replace('"', '\\"')
  enf = build_nginx_csp_include().replace('"', '\\"')
  if not includes_ok:
    ro = "add_header Content-Security-Policy-Report-Only \\\"script-src 'self'\\\";"
  _stub(
    bin_dir,
    "python3",
    f'echo "python3 $*" >> {log}\n'
    'case "$*" in *write_nginx_spa_csp_includes.py*) ;; *) exit 0 ;; esac\n'
    f'printf "%s\\n" "{enf}" > {out_dir}/nginx-csp-machine.inc\n'
    f'printf "%s\\n" "{enf}" > {out_dir}/nginx-csp-pub.inc\n'
    f'printf "%s\\n" "{ro}" > {out_dir}/nginx-csp-machine-report-only.inc\n'
    f'printf "%s\\n" "{ro}" > {out_dir}/nginx-csp-pub-report-only.inc\n',
  )
  _stub(bin_dir, "nginx", f'echo "nginx $*" >> {log}\n')
  env = {
    **os.environ,
    "PATH": f"{bin_dir}:{os.environ['PATH']}",
    "HPCPERFSTATS_PROXY_CSP_OUT_DIR": str(out_dir),
    "HPCPERFSTATS_PROXY_FRONTEND_STATIC": str(tmp_path / "frontend"),
  }
  res = subprocess.run(
    ["sh", str(_ENTRY), "--refresh-csp"],
    capture_output=True,
    text=True,
    env=env,
    check=False,
  )
  calls = log.read_text().splitlines() if log.exists() else []
  return res, calls


def test_refresh_rewrites_validates_and_reloads_nginx(tmp_path: Path) -> None:
  res, calls = _refresh(tmp_path)
  assert res.returncode == 0, res.stderr
  assert "nginx reloaded" in res.stdout
  assert any("write_nginx_spa_csp_includes.py" in c for c in calls)
  assert not any("write_nginx_resolver_include.py" in c for c in calls)
  nginx = [c for c in calls if c.startswith("nginx")]
  assert nginx == ["nginx -t", "nginx -s reload"]


def test_refresh_fails_closed_without_reload_on_a_bad_include(
  tmp_path: Path,
) -> None:
  res, calls = _refresh(tmp_path, includes_ok=False)
  assert res.returncode != 0
  assert "lacks report-uri" in res.stderr
  assert not any(c.startswith("nginx") for c in calls)


def _helper(tmp_path: Path, grep_rc: int):
  log = tmp_path / "compose.log"
  script = f"""
set -euo pipefail
source {_HELPERS}
fake_compose() {{
  echo "$*" >> {log}
  shift 3
  if [ "$1" = grep ]; then return {grep_rc}; fi
}}
PODMAN_COMPOSE=(fake_compose)
refresh_proxy_spa_csp
"""
  res = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
  return res, log.read_text().splitlines()


def test_deploy_helper_runs_the_refresh_on_a_capable_proxy(
  tmp_path: Path,
) -> None:
  res, calls = _helper(tmp_path, grep_rc=0)
  assert res.returncode == 0, res.stderr
  assert calls[-1] == (
    "exec -T proxy /usr/local/bin/proxy_entrypoint.sh --refresh-csp"
  )


def test_deploy_helper_tells_how_to_refresh_an_older_proxy(
  tmp_path: Path,
) -> None:
  res, calls = _helper(tmp_path, grep_rc=1)
  assert res.returncode == 0
  assert "restart proxy" in res.stderr
  assert calls == [
    "exec -T proxy grep -q -- --refresh-csp /usr/local/bin/proxy_entrypoint.sh"
  ]

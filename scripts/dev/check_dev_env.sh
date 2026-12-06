#!/usr/bin/env bash
# Read-only check of a HPCPerfStats development environment.
#
# Runs the Verify step of every stage in
# docs/how-to/develop/set-up-a-dev-environment.md and prints exactly one line
# per stage:
#
#   PASS <N>-<SLUG> <DETAIL>
#   FAIL <N>-<SLUG> <DETAIL>
#
# Exits 0 only when every stage passes, 1 otherwise, 2 on a usage error.
#
# Usage:
#   scripts/dev/check_dev_env.sh [--prefix <WORKSPACE_ROOT>]
#
# --prefix defaults to the parent of the checkout that holds this script; the
# checkout is <WORKSPACE_ROOT>/HPCPerfStats. The links of stage 6 are looked up
# in $HOME/.local/bin, so a scratch HOME checks a scratch layout.
#
# No side effects: the script writes no files, uses no network and starts no
# container. Stage 5 checks configuration only (compose file, INI, rootless
# Podman storage under /data); stage 8 collects the host suite
# (pytest --co) instead of running it. The full test runs are in the doc.
set -euo pipefail

usage() {
  echo "usage: $0 [--prefix <WORKSPACE_ROOT>]" >&2
  exit 2
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
while (($#)); do
  case "$1" in
    --prefix)
      (($# >= 2)) || usage
      PREFIX="$2"
      shift 2
      ;;
    --prefix=*)
      PREFIX="${1#--prefix=}"
      shift
      ;;
    *) usage ;;
  esac
done
PREFIX="${PREFIX%/}"
CHECKOUT="${PREFIX}/HPCPerfStats"
VENV_PY="${PREFIX}/.venv/bin/python3"

# Never write bytecode while checking.
export PYTHONDONTWRITEBYTECODE=1

MIN_CLAUDE_VERSION="2.1.295"
LINK_ENTRIES=("hpcperfstats.ini" "hpcperfstats/site/frontend/node_modules")

DETAIL=""
FAILED=0

# ver_ge A B: true when version A >= version B (sort -V order).
ver_ge() {
  [[ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n 1)" == "$2" ]]
}

# tool_version CMD [ARGS...]: first dotted number CMD prints, empty when CMD
# is missing or fails.
tool_version() {
  local out
  command -v "$1" >/dev/null 2>&1 || return 0
  out="$("$@" 2>&1)" || return 0
  grep -oE '[0-9]+(\.[0-9]+)+' <<<"$out" | head -n 1 || true
}

# report RC N SLUG: print the PASS/FAIL line of stage N with DETAIL.
report() {
  local rc="$1" n="$2" slug="$3"
  if ((rc == 0)); then
    printf 'PASS %s-%s %s\n' "$n" "$slug" "${DETAIL:-ok}"
  else
    printf 'FAIL %s-%s %s\n' "$n" "$slug" "${DETAIL:-failed}"
    FAILED=1
  fi
  DETAIL=""
}

# fail_missing LABEL...: set DETAIL to the missing list and fail when any.
fail_missing() {
  (($#)) || return 0
  DETAIL="missing: $*"
  return 1
}

check_host_packages() {
  local v missing=() found=() tool repos inc
  v="$(tool_version python3.14 --version)"
  if [[ -z "$v" ]] || ! ver_ge "$v" 3.14; then
    DETAIL="python3.14 missing or older than 3.14 (${v:-none})"
    return 1
  fi
  found+=("python3.14=${v}")
  v="$(tool_version python3 --version)"
  if [[ -z "$v" ]] || ! ver_ge "$v" 3.9; then
    DETAIL="system python3 missing or older than 3.9 (${v:-none})"
    return 1
  fi
  found+=("python3=${v}")
  for tool in podman podman-compose node clang; do
    if [[ "$tool" == podman-compose ]]; then
      # `podman-compose version` prints the podman version first.
      v="$(podman-compose version 2>/dev/null | grep -i '^podman-compose' |
        grep -oE '[0-9]+(\.[0-9]+)+' | head -n 1 || true)"
    else
      v="$(tool_version "$tool" --version)"
    fi
    if [[ -z "$v" ]]; then
      missing+=("$tool")
    else
      found+=("${tool}=${v}")
    fi
  done
  for tool in git gcc g++ make cmake pkg-config autoreconf npm zstd rsync; do
    command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
  done
  command -v fd >/dev/null 2>&1 || command -v fdfind >/dev/null 2>&1 ||
    missing+=("fd-find")
  inc="$(python3.14 -c \
    'import sysconfig; print(sysconfig.get_paths()["include"])' 2>/dev/null ||
    true)"
  [[ -n "$inc" && -f "${inc}/Python.h" ]] || missing+=("python3.14-devel")
  pkg-config --exists libmariadb 2>/dev/null ||
    missing+=("mariadb-connector-c-devel")
  pkg-config --exists libibmad 2>/dev/null || missing+=("rdma-core-devel")
  fail_missing "${missing[@]}" || return 1
  repos="$(dnf -C -q repolist --enabled 2>/dev/null || true)"
  if ! grep -qiE '^(crb|codeready)' <<<"$repos"; then
    DETAIL="CRB repository not enabled (dnf -C repolist --enabled)"
    return 1
  fi
  DETAIL="${found[*]} crb=enabled"
}

check_layout() {
  local v top
  if [[ ! -f "${CHECKOUT}/pyproject.toml" ]]; then
    DETAIL="no checkout at ${CHECKOUT} (pyproject.toml missing)"
    return 1
  fi
  top="$(git -C "$CHECKOUT" rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ "$top" != "$(cd "$CHECKOUT" && pwd -P)" ]]; then
    DETAIL="${CHECKOUT} is not the top of a git checkout"
    return 1
  fi
  v="$(tool_version "$VENV_PY" --version)"
  if [[ -z "$v" ]] || ! ver_ge "$v" 3.14; then
    DETAIL="${VENV_PY} missing or older than 3.14 (${v:-none})"
    return 1
  fi
  DETAIL="checkout=${CHECKOUT} venv-python=${v}"
}

check_git_hooks() {
  local tool hook path missing=()
  for tool in pre-commit pytest ruff; do
    [[ -x "${PREFIX}/.venv/bin/${tool}" ]] || missing+=(".venv/bin/${tool}")
  done
  for hook in pre-commit pre-push; do
    path="$(git -C "$CHECKOUT" rev-parse --git-path "hooks/${hook}" \
      2>/dev/null || true)"
    [[ -n "$path" && "$path" != /* ]] && path="${CHECKOUT}/${path}"
    if [[ -z "$path" || ! -f "$path" ]] || ! grep -q 'pre-commit' "$path"; then
      missing+=("git-hook:${hook}")
    fi
  done
  [[ -d "${CHECKOUT}/hpcperfstats/site/frontend/node_modules" ]] ||
    missing+=("hpcperfstats/site/frontend/node_modules")
  fail_missing "${missing[@]}" || return 1
  DETAIL="dev extras, pre-commit and pre-push hooks, node_modules present"
}

check_monitor_deps() {
  local lib missing=()
  local deps="${PREFIX}/.build/prefix-static/lib"
  local tree="${CHECKOUT}/monitor/.build-static"
  for lib in libev.a librabbitmq.a; do
    [[ -f "${deps}/${lib}" ]] || missing+=(".build/prefix-static/lib/${lib}")
  done
  [[ -f "${tree}/Makefile" ]] || missing+=("monitor/.build-static/Makefile")
  [[ -x "${tree}/src/hpcperfstatsd" ]] ||
    missing+=("monitor/.build-static/src/hpcperfstatsd")
  fail_missing "${missing[@]}" || return 1
  DETAIL="static deps and configured build tree present"
}

check_compose() {
  local info rootless graph volume missing=() f
  for f in docker-compose.yaml hpcperfstats.ini; do
    [[ -f "${CHECKOUT}/${f}" ]] || missing+=("$f")
  done
  command -v podman >/dev/null 2>&1 || missing+=(podman)
  fail_missing "${missing[@]}" || return 1
  info="$(podman info --format \
    '{{.Host.Security.Rootless}} {{.Store.GraphRoot}} {{.Store.VolumePath}}' \
    2>/dev/null || true)"
  read -r rootless graph volume <<<"$info" || true
  if [[ "${rootless:-}" != "true" ]]; then
    DETAIL="podman is not rootless (podman info: ${info:-no output})"
    return 1
  fi
  if [[ "${graph:-}" != /data/* || "${volume:-}" != /data/* ]]; then
    DETAIL="podman storage not under /data"
    DETAIL+=" (graph=${graph:-} volumes=${volume:-})"
    return 1
  fi
  DETAIL="compose file and INI present, rootless graph=${graph}"
}

# link_ok NAME SCRIPT: $HOME/.local/bin/NAME links to scripts/dev/SCRIPT of
# the checkout and is the NAME found on PATH.
link_ok() {
  local link="${HOME}/.local/bin/$1"
  local want="${CHECKOUT}/scripts/dev/$2"
  local got on_path
  if [[ ! -L "$link" ]]; then
    DETAIL="${link} is not a symlink"
    return 1
  fi
  got="$(readlink -f "$link" 2>/dev/null || true)"
  if [[ ! -f "$want" || "$got" != "$(readlink -f "$want")" ]]; then
    DETAIL="${link} -> ${got:-?}, want ${want}"
    return 1
  fi
  on_path="$(command -v "$1" 2>/dev/null || true)"
  if [[ "$on_path" != "$link" ]]; then
    DETAIL="$1 on PATH is ${on_path:-missing}, want ${link}"
    return 1
  fi
}

check_isolated_commit() {
  local entries entry lockmodule hook
  link_ok git-isolated-commit isolated_commit.py || return 1
  link_ok git-isolated-push isolated_push.py || return 1
  hook="$(git -C "$CHECKOUT" rev-parse --git-path hooks/pre-push \
    2>/dev/null || true)"
  [[ "$hook" == /* ]] || hook="${CHECKOUT}/${hook}"
  if [[ -f "$hook" ]] && ! grep -q 'isolated_push.py' "$hook"; then
    DETAIL="pre-push wrapper not installed: run git isolated-push install"
    return 1
  fi
  entries="$(git -C "$CHECKOUT" config --get-all isolated-commit.link \
    2>/dev/null || true)"
  for entry in "${LINK_ENTRIES[@]}"; do
    if ! grep -qxF "$entry" <<<"$entries"; then
      DETAIL="isolated-commit.link entry missing: ${entry}"
      return 1
    fi
  done
  lockmodule="${HPC_ISOLATED_COMMIT_LOCKMODULE:-}"
  if [[ -z "$lockmodule" ]]; then
    lockmodule="$(git -C "$CHECKOUT" config --get isolated-commit.lockmodule \
      2>/dev/null || true)"
  fi
  if [[ -z "$lockmodule" ]]; then
    DETAIL="lockmodule unset, session git lock off"
    [[ -f "$HOME/.claude/hooks/session_presence.py" ]] || return 0
    DETAIL="${DETAIL}; ~/.claude/hooks/session_presence.py is installed"
    return 1
  fi
  [[ "$lockmodule" == \~/* ]] && lockmodule="${HOME}/${lockmodule#\~/}"
  [[ "$lockmodule" == /* ]] || lockmodule="${CHECKOUT}/${lockmodule}"
  if [[ ! -f "$lockmodule" ]]; then
    DETAIL="lock module ${lockmodule} does not exist"
    return 1
  fi
  DETAIL="links and isolated-commit.link entries set, lockmodule=${lockmodule}"
}

# Reads the checkout's .claude/settings.json and settings.local.json; prints
# the agent profile, or exits nonzero with the reason.
read -r -d '' SETTINGS_PY <<'PY' || true
import json, pathlib, sys

root = pathlib.Path(sys.argv[1])

def strings(node):
  if isinstance(node, dict):
    for value in node.values():
      yield from strings(value)
  elif isinstance(node, list):
    for value in node:
      yield from strings(value)
  elif isinstance(node, str):
    yield node

def load(rel):
  try:
    return json.loads((root / rel).read_text())
  except (OSError, ValueError) as exc:
    sys.exit(f"{rel} unreadable: {exc}")

refs = set()
for text in strings(load(".claude/settings.json").get("hooks") or {}):
  for word in text.replace('"', " ").split():
    if "/.claude/hooks/" in word:
      refs.add(word.split("/.claude/hooks/", 1)[1])
if not refs:
  sys.exit(".claude/settings.json runs no .claude/hooks/ script")
gone = sorted(r for r in refs if not (root / ".claude/hooks" / r).is_file())
if gone:
  sys.exit("hook scripts missing: " + " ".join(gone))
env = load(".claude/settings.local.json").get("env") or {}
profile = env.get("HPCPERFSTATS_AGENT_PROFILE", "")
if profile not in ("container", "monitor", "dual"):
  sys.exit(f"HPCPERFSTATS_AGENT_PROFILE invalid: {profile!r}")
print(profile)
PY

check_claude_code() {
  local v out
  v="$(tool_version claude --version)"
  if [[ -z "$v" ]] || ! ver_ge "$v" "$MIN_CLAUDE_VERSION"; then
    DETAIL="claude missing or older than ${MIN_CLAUDE_VERSION} (${v:-none})"
    return 1
  fi
  if [[ ! -f "${CHECKOUT}/CLAUDE.md" ]]; then
    DETAIL="${CHECKOUT}/CLAUDE.md missing"
    return 1
  fi
  if [[ ! -f "${CHECKOUT}/CLAUDE.local.md" ]]; then
    DETAIL="CLAUDE.local.md missing (copy CLAUDE.local.md.example)"
    return 1
  fi
  if ! out="$(python3 -c "$SETTINGS_PY" "$CHECKOUT" 2>&1)"; then
    DETAIL="${out//$'\n'/ }"
    return 1
  fi
  DETAIL="claude=${v} project hooks present profile=${out}"
}

check_tests() {
  local out rc=0 count targets=(hpcperfstats)
  if [[ ! -x "$VENV_PY" ]]; then
    DETAIL="${VENV_PY} missing"
    return 1
  fi
  [[ -d "${CHECKOUT}/scripts/dev/tests" ]] && targets+=(scripts/dev/tests)
  out="$(cd "$CHECKOUT" && "$VENV_PY" -m pytest --co -q -p no:cacheprovider \
    -m "not compose_db" "${targets[@]}" 2>&1)" || rc=$?
  count="$(grep -oE '[0-9]+(/[0-9]+)? tests? collected' <<<"$out" |
    tail -n 1 || true)"
  if ((rc != 0)) || [[ -z "$count" ]]; then
    DETAIL="pytest collection failed (exit ${rc}): $(tail -n 1 <<<"$out")"
    return 1
  fi
  DETAIL="${count} (${targets[*]})"
}

rc=0; check_host_packages || rc=$?; report "$rc" 1 host-packages
rc=0; check_layout || rc=$?; report "$rc" 2 layout
rc=0; check_git_hooks || rc=$?; report "$rc" 3 git-hooks
rc=0; check_monitor_deps || rc=$?; report "$rc" 4 monitor-deps
rc=0; check_compose || rc=$?; report "$rc" 5 compose
rc=0; check_isolated_commit || rc=$?; report "$rc" 6 isolated-commit
rc=0; check_claude_code || rc=$?; report "$rc" 7 claude-code
rc=0; check_tests || rc=$?; report "$rc" 8 tests
exit "$FAILED"

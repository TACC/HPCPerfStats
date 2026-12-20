#!/bin/sh
# Run the Python unit tests of the node checks (journal_check, opa_pma, dram_oracle) with the repo
# venv, else python3 (the checks need Python 3.7+, like the shm validators).
set -e

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "${ROOT}/../.." && pwd)"
VENV_PY="${REPO_ROOT}/.venv/bin/python3"
if test ! -x "${VENV_PY}" || ! "${VENV_PY}" -c "import sys" >/dev/null 2>&1; then
  VENV_PY="$(command -v python3)"
fi

"${VENV_PY}" "${ROOT}/tests/test_node_checks.py"
echo "test_node_checks passed"

#!/usr/bin/env bash
# Full rootless Podman container acceptance: the compose workflow matrix,
# then the isolated hpcperfstats-dev stack, then the proof that test-project
# teardown left unrelated Podman assets alone. The steps run one after
# another, never in the background, so no two of them touch a compose
# project at the same time. Output also goes to
# test_runs/linux_podman_container_acceptance.log.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
mkdir -p test_runs

{
  tests/run_all_compose_workflows.sh test_runs/linux_podman_all_compose.md &&
    tests/run_podman_development_stack_verify.sh &&
    tests/verify_podman_project_isolation.sh
} 2>&1 | tee test_runs/linux_podman_container_acceptance.log
echo PODMAN_CONTAINER_ACCEPTANCE_PASS

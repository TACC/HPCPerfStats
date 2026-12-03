#!/bin/sh
# Contract: hpcperfstats.service caps daemon memory in its cgroup (MemoryAccounting=yes,
# MemoryHigh=256M, MemoryMax=512M) and restarts it after an OOM kill (Restart=always).
# HPCPERFSTATS_SERVICE_UNIT overrides the unit path (negative controls on a modified copy).
set -eu
UNIT="${HPCPERFSTATS_SERVICE_UNIT:-$(cd "$(dirname "$0")/.." && pwd)/src/hpcperfstats.service}"
test -f "${UNIT}" || {
  echo "missing unit ${UNIT}" >&2
  exit 1
}

# Only the [Service] section counts; the last assignment of a key wins, as in systemd.
service_value() {
  awk -v k="$1" '
    /^\[/ { in_svc = ($0 == "[Service]") }
    in_svc && index($0, k "=") == 1 { v = substr($0, length(k) + 2); found = 1 }
    END { if (found) print v }
  ' "${UNIT}"
}

fail=0
for kv in MemoryAccounting=yes MemoryHigh=256M MemoryMax=512M Restart=always; do
  key="${kv%%=*}"
  want="${kv#*=}"
  got="$(service_value "${key}")"
  if [ "${got}" != "${want}" ]; then
    echo "[Service] ${key}: want '${want}', got '${got:-<unset>}' (${UNIT})" >&2
    fail=1
  fi
done
[ "${fail}" -eq 0 ] || exit 1
echo "test_service_unit_contract.sh passed"

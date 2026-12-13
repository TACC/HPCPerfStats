#!/bin/sh
# scripts/consumer_parse_check.py on captures built from the synthetic fixture (a sent2 one and a
# sent3 one with a -13 PMU_CONTENDED fp_ops_retired row under cpu_counter_mode reduced): sentinel
# rows parse as -n with no delta, no negative delta. SKIP (77) without the repo .venv.
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "${ROOT}/../.." && pwd)"
PY="${REPO_ROOT}/.venv/bin/python3"
if test ! -x "${PY}"; then
  echo "SKIP: no repo .venv (${PY})"
  exit 77
fi
SYN="${ROOT}/tests/expected/synthetic_fixture"
WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

# shellcheck disable=SC2016 # literal $ in sed script
sed 's/^\$uptime 1000$/&\n$build synthetic_debug_tier1\n$sentinels 2\n$cpu_counter_mode reduced auto/' "${SYN}/schema" >"${WORK}/schema"
sed 's/^host_net eth0 @full 10 11 12$/host_net eth0 @full 10 -3 12/' "${SYN}/full" >"${WORK}/t0"
sed -e 's/^1234567890\.000000/1234567950.000000/' \
  -e 's/^host_net eth0 @full 10 11 12$/host_net eth0 @full 15 -10 14/' "${SYN}/full" >"${WORK}/t1"

rc=0
"${PY}" "${ROOT}/scripts/consumer_parse_check.py" --schema "${WORK}/schema" "${WORK}/t0" "${WORK}/t1" \
  >"${WORK}/out.txt" || rc=$?
cat "${WORK}/out.txt"
if test "${rc}" = 77; then
  exit 77
fi
test "${rc}" = 0
grep -q '^PASS consumer_parse python (.*, 2 sentinel)' "${WORK}/out.txt"

# Negative control: a sentinel on a row the consumer drops (type not in the schema) is a FAIL.
printf '%s\n' 'host_unknown dev0 @full -3' >>"${WORK}/t1"
if "${PY}" "${ROOT}/scripts/consumer_parse_check.py" --schema "${WORK}/schema" "${WORK}/t0" \
  "${WORK}/t1" >"${WORK}/bad.txt"; then
  echo "FAIL: dropped sentinel row not detected" >&2
  cat "${WORK}/bad.txt" >&2
  exit 1
fi
grep -q 'sentinel rows for 3 tokens' "${WORK}/bad.txt"

# A catalog v3 capture of a reduced x86 host whose FLOP total is withheld (-13) for one sample
# while another program holds the PMU, then reads again. The -13 row parses as -13 with no delta, and the
# recovered value after the non-bridgeable gap gives no negative delta. Its banner carries the
# `rotated <G>` token current daemons print, which the consumer tolerates.
# shellcheck disable=SC2016 # literal $ in sed script
sed -e 's/^\$uptime 1000$/&\n$build synthetic_debug_tier1\n$sentinels 3\n$cpu_counter_mode reduced auto rotated 1/' \
  -e 's/^!host_ps .*/&\n!host_cpu_hw cycles_unhalted_core,E,W=48 fp_ops_retired,E,U=FLOP/' \
  "${SYN}/schema" >"${WORK}/schema3"
for i in 0 1 2; do
  sed "s/^1234567890\.000000/123456789${i}.500000/" "${SYN}/full" >"${WORK}/v3_${i}"
done
printf '%s\n' 'host_cpu_hw 0 @full 1000 5000' >>"${WORK}/v3_0"
printf '%s\n' 'host_cpu_hw 0 @full 2000 -13' >>"${WORK}/v3_1"
printf '%s\n' 'host_cpu_hw 0 @full 3000 9000' >>"${WORK}/v3_2"
"${PY}" "${ROOT}/scripts/consumer_parse_check.py" --schema "${WORK}/schema3" "${WORK}/v3_0" \
  "${WORK}/v3_1" "${WORK}/v3_2" >"${WORK}/out3.txt"
cat "${WORK}/out3.txt"
grep -q '^PASS consumer_parse python (.*, 1 sentinel)' "${WORK}/out3.txt"
echo "test_consumer_parse_shm_capture passed"

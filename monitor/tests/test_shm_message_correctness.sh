#!/usr/bin/env bash
# Validate shm message correctness on the committed synthetic fixtures (knob-0 capture, a
# sentinel-on variant, cross-sample). The live-slug golden check is test_shm_message_golden.sh.
set -euo pipefail

MONITOR_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "${MONITOR_ROOT}/../.." && pwd)"
VENV_PY="${REPO_ROOT}/.venv/bin/python"
VALIDATOR="${MONITOR_ROOT}/scripts/validate_shm_messages.py"
SYNTHETIC_DIR="${MONITOR_ROOT}/tests/expected/synthetic_fixture"

if [[ ! -x "${VENV_PY}" ]] || ! "${VENV_PY}" -c "import sys" >/dev/null 2>&1; then
  VENV_PY="$(command -v python3)"
fi

run_validate() {
  local caps="$1"
  local manifest="$2"
  local fixture="$3"
  local label="$4"
  shift 4
  echo "=== validate_shm_messages (${label}) ==="
  "${VENV_PY}" "${VALIDATOR}" \
    --capabilities "${caps}" \
    --manifest "${manifest}" \
    --shm-dir "${fixture}" \
    --fixture-dir "${fixture}" \
    --no-live-spot-check \
    --no-freshness \
    "$@"
}

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

# The committed fixture has no $sentinels banner (a pre-sentinel archive): sentinel layers SKIP.
run_validate \
  "${SYNTHETIC_DIR}/monitor-build-capabilities.json" \
  "${SYNTHETIC_DIR}/expectations_synthetic_debug_tier1.json" \
  "${SYNTHETIC_DIR}" \
  "synthetic_fixture" | tee "${WORK}/nobanner.txt"
grep -q '^SKIP sentinel layers' "${WORK}/nobanner.txt"
if grep -q '^PASS sentinel' "${WORK}/nobanner.txt"; then
  echo "FAIL: banner-less capture reported a sentinel PASS" >&2
  exit 1
fi

# Sentinel-on variant: banner plus catalog tokens validate and are counted per code.
mkdir "${WORK}/sent2"
cp "${SYNTHETIC_DIR}"/fast "${WORK}/sent2/"
# shellcheck disable=SC2016 # literal $ in sed script
sed 's/^\$uptime 1000$/&\n$sentinels 2\n$cpu_counter_mode n\/a auto/' "${SYNTHETIC_DIR}/schema" >"${WORK}/sent2/schema"
sed 's/^host_net eth0 @full 10 11 12$/host_net eth0 @full 10 -3 -10/' "${SYNTHETIC_DIR}/full" \
  >"${WORK}/sent2/full"
run_validate \
  "${SYNTHETIC_DIR}/monitor-build-capabilities.json" \
  "${SYNTHETIC_DIR}/expectations_synthetic_debug_tier1.json" \
  "${WORK}/sent2" \
  "synthetic_fixture sent2" | tee "${WORK}/sent2.txt"
grep -q '^PASS sentinel banner v2' "${WORK}/sent2.txt"
grep -q '^NOTE sentinel full: NOT_BUILT=1 READ_FAILED=1' "${WORK}/sent2.txt"

# An out-of-catalog negative value must fail row validation.
sed 's/ -10$/ -99/' "${WORK}/sent2/full" >"${WORK}/sent2/full.bad" && mv "${WORK}/sent2/full.bad" "${WORK}/sent2/full"
if run_validate \
  "${SYNTHETIC_DIR}/monitor-build-capabilities.json" \
  "${SYNTHETIC_DIR}/expectations_synthetic_debug_tier1.json" \
  "${WORK}/sent2" \
  "synthetic_fixture -99" >"${WORK}/bad.txt" 2>&1; then
  echo "FAIL: -99 accepted" >&2
  exit 1
fi
grep -q 'neither unsigned nor a catalog sentinel' "${WORK}/bad.txt"

# Under catalog v4 and cpu_counter_mode reduced, an x86 host_cpu_hw row whose FLOP total reads
# PMU_CONTENDED (-13) and whose self-rotated per-width keys (schema G=3) read ROTATED_OUT (-14)
# passes; -13 on instr_retired, -14 on a key without G=<n> and DISABLED (-12) each FAIL.
HW_KEYS="instr_retired_any,E,W=48 cycles_unhalted_core,E,W=48 cycles_unhalted_ref,E,W=48"
HW_KEYS="${HW_KEYS} retired_instructions,E,W=48 instr_retired,E,W=48 aperf,E,W=48 mperf,E,W=48"
for p in double single; do
  for w in scalar 128b_packed 256b_packed 512b_packed; do
    HW_KEYS="${HW_KEYS} fp_arith_inst_retired_${w}_${p},E,W=48,G=3"
  done
done
HW_KEYS="${HW_KEYS} cpu_clock_est_cycles,E,W=64 arm_est_flops,E,W=64,U=FLOP arm_int8_ops,E,W=48"
HW_KEYS="${HW_KEYS} arm_int16_ops,E,W=48 fp_ops_retired,E,W=64,U=FLOP amd_fp_dp_ops,E,W=64,U=FLOP"
HW_KEYS="${HW_KEYS} pmu_enabled_time,E,W=64,U=ns pmu_running_time,E,W=64,U=ns"
HW_KEYS="${HW_KEYS} pmu_solo_running_time,E,W=64,U=ns"
HW_HEAD="7000 9000 8000 -2 7000 9000 8000 -14 -14 -14 -14 -14 -14 -14 -14 9000 -2 -2 -2"
HW_TAIL="-2 2000000000 1000000000 2000000000"
mkdir "${WORK}/sent4"
# The schema payload ends with a full sample, so it gets the row too.
sent4_rows() {
  local row="$1"
  # shellcheck disable=SC2016 # literal $ in sed script
  sed -e 's/^\$uptime 1000$/&\n$sentinels 4\n$cpu_counter_mode reduced auto rotated 3/' \
    -e "s/^!host_ps .*/&\n!host_cpu_hw ${HW_KEYS}/" \
    -e "s/^host_ps - @full .*/&\nhost_cpu_hw 0 @full ${row}/" "${SYNTHETIC_DIR}/schema" \
    >"${WORK}/sent4/schema"
  sed "s/^host_ps - @fast .*/&\nhost_cpu_hw 0 @fast ${row}/" "${SYNTHETIC_DIR}/fast" >"${WORK}/sent4/fast"
  sed "s/^host_ps - @full .*/&\nhost_cpu_hw 0 @full ${row}/" "${SYNTHETIC_DIR}/full" >"${WORK}/sent4/full"
}
# sent4_fails LABEL PATTERN: the current sent4 capture FAILs and the report names PATTERN.
sent4_fails() {
  if run_validate \
    "${SYNTHETIC_DIR}/monitor-build-capabilities.json" \
    "${WORK}/sent4_manifest.json" \
    "${WORK}/sent4" \
    "synthetic_fixture sent4 $1" >"${WORK}/sent4_bad.txt" 2>&1; then
    echo "FAIL: $1 accepted" >&2
    exit 1
  fi
  grep -q -- "$2" "${WORK}/sent4_bad.txt"
}
"${VENV_PY}" -c '
import json, sys
m = json.load(open(sys.argv[1]))
keys = sys.argv[3].split()
m["types"]["host_cpu_hw"] = {"schema_keys": keys, "fast_keys": keys,
                             "schema_key_names": [k.split(",")[0] for k in keys], "devices": ["0"]}
json.dump(m, open(sys.argv[2], "w"))
' "${SYNTHETIC_DIR}/expectations_synthetic_debug_tier1.json" "${WORK}/sent4_manifest.json" "${HW_KEYS}"
sent4_rows "${HW_HEAD} -13 ${HW_TAIL}"
run_validate \
  "${SYNTHETIC_DIR}/monitor-build-capabilities.json" \
  "${WORK}/sent4_manifest.json" \
  "${WORK}/sent4" \
  "synthetic_fixture sent4" | tee "${WORK}/sent4.txt"
grep -q '^PASS sentinel banner v4' "${WORK}/sent4.txt"
grep -q '^NOTE sentinel full: .*PMU_CONTENDED=1 ROTATED_OUT=8' "${WORK}/sent4.txt"
grep -q '^PASS cpu_counter_mode reduced (requested auto) key sets' "${WORK}/sent4.txt"
sent4_rows "${HW_HEAD/7000 9000 8000 -2 7000/7000 9000 8000 -2 -13} 64 ${HW_TAIL}"
sent4_fails "-13 on instr_retired" 'instr_retired is PMU_CONTENDED under cpu_counter_mode reduced'
sent4_rows "${HW_HEAD/7000 9000 8000 -2 7000/7000 9000 8000 -2 -14} 64 ${HW_TAIL}"
sent4_fails "-14 without G" 'instr_retired is ROTATED_OUT without a G=<n> schema option'
sent4_rows "${HW_HEAD/-14 -14 -14 -14 -14 -14 -14 -14/-12 -14 -14 -14 -14 -14 -14 -14} 64 ${HW_TAIL}"
sent4_fails "-12" 'fp_arith_inst_retired_scalar_double is DISABLED'

CROSS_SAMPLE_FIXTURE="${MONITOR_ROOT}/tests/expected/cross_sample_fixture"
echo "=== validate_shm_messages (cross_sample_fixture) ==="
"${VENV_PY}" "${VALIDATOR}" \
  --capabilities "${SYNTHETIC_DIR}/monitor-build-capabilities.json" \
  --manifest "${SYNTHETIC_DIR}/expectations_synthetic_debug_tier1.json" \
  --shm-dir "${SYNTHETIC_DIR}" \
  --fixture-dir "${SYNTHETIC_DIR}" \
  --cross-sample-fixture-dir "${CROSS_SAMPLE_FIXTURE}" \
  --consumer-parse-check \
  --no-live-spot-check \
  --no-freshness | tee "${WORK}/cross.txt"
grep -Eq '^(PASS|SKIP) consumer_parse' "${WORK}/cross.txt"
echo "test_shm_message_correctness.sh: OK (synthetic, sent2, sent4, cross_sample)"

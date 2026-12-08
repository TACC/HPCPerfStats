#!/bin/sh
# cpu_counter_mode `fit` was renamed `reduced`. This fails on any line of the monitor tree that
# still names fit as a cpu_counter_mode value, unless the line carries the marker `legacy-fit`
# (in a comment) or uses a FIT_LEGACY constant: the legacy conf parse branch, the banner readers'
# old-archive map and the legacy test cases. The allowlist is that line marker, not a file list,
# so a new mode `fit` in an allowed file still fails. Whole-file exclusions are records and
# history only: docs/reference/legacy-formats.md (old archive formats), the hpcperfstats.spec
# %changelog (release history), measurement records and this script. The schedule-fit words
# (--allow-fit, ScheduleDoesNotFit, fit_steps, auto-fit) are not mode names and never match.
#
# Run by the Automake wrapper with the build tree as $1; the source tree comes from this
# script's own path, so the build directory need not exist.
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SELF="tests/test_cpu_counter_mode_rename.sh"

# Mode-context spellings of fit: the conf / log form, the C enum and mode bits, quoted values,
# the banner and verdict forms, the harness row and fixture names.
PATTERN='cpu_counter_mode[ =:]+`?fit\b|CPU_COUNTER_MODE_FIT|\bIN_FIT\b|"fit"'
PATTERN="${PATTERN}|'fit'|\`fit\`|daemon-fit|\\bfit (set|row|rows|mode|events)\\b"
PATTERN="${PATTERN}|\\bfit ?(/|\\||or) ?\`?full\\b|auto, fit\\b|\\bmode fit\\b|_fit\\.json"
PATTERN="${PATTERN}|\\bX86_FIT_|\\bINTEL_FIT_"

cd "${ROOT}"
hits="$(
  for d in src tests scripts python measurement docs site; do
    test -d "$d" && find "$d" \( -name __pycache__ -o -name node_modules \) -prune -o -type f -print
  done
  for f in README.md Makefile.am configure.ac; do
    test -f "$f" && echo "$f"
  done
)"

fail=0
for f in ${hits}; do
  case "$f" in
  "${SELF}" | docs/reference/legacy-formats.md) continue ;;
  docs/measurements/* | measurement/records/* | measurement/*/records/*) continue ;;
  esac
  out="$(grep -nIE -- "${PATTERN}" "$f" 2>/dev/null || true)"
  test -n "${out}" || continue
  bad="$(printf '%s\n' "${out}" | grep -vE 'legacy-fit|FIT_LEGACY' || true)"
  if test -n "${bad}"; then
    printf '%s\n' "${bad}" | sed "s|^|${f}:|" >&2
    fail=1
  fi
done

# The spec: everything before %changelog (release history is not rewritten).
if test -f hpcperfstats.spec; then
  bad="$(sed '/^%changelog/,$d' hpcperfstats.spec | grep -nIE -- "${PATTERN}" \
    | grep -vE 'legacy-fit|FIT_LEGACY' || true)"
  if test -n "${bad}"; then
    printf '%s\n' "${bad}" | sed 's|^|hpcperfstats.spec:|' >&2
    fail=1
  fi
fi

if test "${fail}" -ne 0; then
  echo "test_cpu_counter_mode_rename: cpu_counter_mode fit is renamed reduced; mark a line" \
    "that must still name the old value with a legacy-fit comment" >&2
  exit 1
fi
echo "test_cpu_counter_mode_rename passed"

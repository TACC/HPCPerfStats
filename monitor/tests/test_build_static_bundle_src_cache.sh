#!/usr/bin/env bash
# build_static_bundle.sh --deps-only with HPC_BUNDLE_SRC_CACHE builds the pinned deps from the
# cached tarballs and never downloads: a tarball missing from the cache or not gzip stops the
# build (scripts/campaign_pin_gate.sh runs the node's prepare offline this way).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="${ROOT}/scripts/build_static_bundle.sh"
T="$(mktemp -d)"
trap 'rm -rf "${T}"' EXIT

pin() { sed -n "s/^${1}=\"\\(.*\\)\"$/\\1/p" "${BUNDLE}" | head -n 1; }
LIBEV="libev-$(pin STATIC_PIN_LIBEV_VERSION)"
RMQ="rabbitmq-c-$(pin STATIC_PIN_RABBITMQ_C_VERSION)"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# A curl / wget call is a download: record it and fail.
mkdir -p "${T}/bin"
for tool in curl wget; do
  printf '#!/bin/sh\necho "%s $*" >>"%s/downloads"\nexit 1\n' "${tool}" "${T}" >"${T}/bin/${tool}"
  chmod +x "${T}/bin/${tool}"
done

# A libev source tree whose configure writes a Makefile that installs PREFIX/lib/libev.a.
mkdir -p "${T}/pkg/${LIBEV}" "${T}/cache"
cat >"${T}/pkg/${LIBEV}/configure" <<'EOF'
#!/bin/sh
for a; do case "$a" in --prefix=*) p="${a#--prefix=}" ;; esac; done
printf 'all:\n\ttrue\ninstall:\n\tmkdir -p %s/lib\n\ttouch %s/lib/libev.a\n' "$p" "$p" >Makefile
EOF
chmod +x "${T}/pkg/${LIBEV}/configure"
tar -C "${T}/pkg" -czf "${T}/cache/${LIBEV}.tar.gz" "${LIBEV}"

run_deps() {
  local n="$1"
  rm -f "${T}/downloads"
  set +e
  env PATH="${T}/bin:${PATH}" PREFIX="${T}/prefix${n}" SRCDIR="${T}/src${n}" \
    HPC_BUNDLE_SRC_CACHE="${T}/cache" "${BUNDLE}" --deps-only >"${T}/out${n}" 2>&1
  RC=$?
  set -e
}

# libev comes from the cache; rabbitmq-c is not cached, so the build stops without a download.
run_deps 1
test "${RC}" -ne 0 || fail "deps build passed without a cached ${RMQ}.tar.gz"
test -f "${T}/prefix1/lib/libev.a" || fail "libev.a not built from the cached ${LIBEV}.tar.gz"
test ! -e "${T}/downloads" || fail "downloaded with HPC_BUNDLE_SRC_CACHE set: $(cat "${T}/downloads")"
grep -q "${RMQ}.tar.gz is not in HPC_BUNDLE_SRC_CACHE" "${T}/out1" \
  || fail "no missing-tarball line for ${RMQ}: $(tail -n 5 "${T}/out1")"

# A cached tarball that is not gzip stops the build before tar.
echo "<html>not found</html>" >"${T}/cache/${LIBEV}.tar.gz"
run_deps 2
test "${RC}" -ne 0 || fail "deps build passed with a corrupt cached ${LIBEV}.tar.gz"
grep -q "not a valid gzip archive" "${T}/out2" || fail "no gzip line: $(tail -n 5 "${T}/out2")"
test ! -e "${T}/downloads" || fail "downloaded after a corrupt cached tarball"

echo "PASS test_build_static_bundle_src_cache"

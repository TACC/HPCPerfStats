# Web + pipeline image bake (compose service web; image hpcperfstats).
# Path: services-conf/pipeline_web.Dockerfile — build context must stay repo root (./).
# Build frontend assets in a dedicated node stage.
# COPY is scoped to frontend inputs so Python/backend changes do not bust npm layers.
FROM node:26.13.1-alpine3.24 AS frontend-builder
# Pin npm 12+ before package install: dependency lifecycle scripts are opt-in
# (allowScripts) so wormed preinstall hooks cannot run by default.
ARG NPM_VERSION=12.2.3
RUN apk add --no-cache bash git \
    && npm install -g "npm@${NPM_VERSION}" \
    && npm --version
ENV NEXT_TELEMETRY_DISABLED=1

WORKDIR /home/hpcperfstats/hpcperfstats/site/frontend

# Dependencies: cached until package-lock.json changes.
COPY --chown=node:node hpcperfstats/site/frontend/package.json \
    hpcperfstats/site/frontend/package-lock.json \
    ./
# Vite and @vitejs/plugin-react are devDependencies used by Vitest; they must be present to build.
RUN /bin/bash -o pipefail -c "npm ci"

# OpenAPI (Orval) + site identity ini: cached until spec or ini template changes.
WORKDIR /home/hpcperfstats
COPY --chown=node:node hpcperfstats/site/openapi/openapi.yaml \
    hpcperfstats/site/openapi/
COPY --chown=node:node hpcperfstats.ini ./

WORKDIR /home/hpcperfstats/hpcperfstats/site/frontend

# Frontend source: cached until site/frontend changes.
COPY --chown=node:node hpcperfstats/site/frontend/ ./

# Context .git for SPA commit bake (checkout root = /home/hpcperfstats).
# Optional ARG override; do not ENV=unknown before build — that leaves the SPA
# with an empty SITE_GIT_COMMIT when git rev-parse also fails silently.
# The same .git feeds git describe (staff version tag + commits past it);
# pyproject.toml's [project] version feeds the staff "<version> candidate" line.
COPY .git /home/hpcperfstats/.git
COPY --chown=node:node pyproject.toml /home/hpcperfstats/pyproject.toml
ARG HPCPERFSTATS_GIT_COMMIT=unknown
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  git config --global --add safe.directory /home/hpcperfstats; \
  COMMIT="${HPCPERFSTATS_GIT_COMMIT:-unknown}"; \
  if [[ -z "${COMMIT}" || "${COMMIT}" == "unknown" ]]; then \
    COMMIT="$(git -C /home/hpcperfstats rev-parse HEAD)"; \
  fi; \
  export HPCPERFSTATS_GIT_COMMIT="${COMMIT}"; \
  echo "frontend-builder: HPCPERFSTATS_GIT_COMMIT=${HPCPERFSTATS_GIT_COMMIT}"; \
  npm run build:prod'

WORKDIR /home/hpcperfstats
RUN /bin/bash -o pipefail -c "\
    mkdir -p /tmp/frontend-static && \
    cp -a hpcperfstats/site/hpcperfstats_site/static/frontend/. /tmp/frontend-static/"

# Dependency slices of pyproject.toml, copied into python-build.
FROM debian:trixie-20261123-slim AS python-requirements
RUN /bin/bash -o pipefail -c "apt-get update -y \
  && apt-get install -y --no-install-recommends python3 \
  && rm -rf /var/lib/apt/lists/*"
WORKDIR /home/hpcperfstats
COPY pyproject.toml ./

# 1) Requirements slices from pyproject (no pip).
# Split mkl-src: numpy first, then numexpr (VML via site.cfg), then pandas.
# Under --no-build-isolation, numexpr setup.py imports numpy during metadata.
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  python3 -c "import re, tomllib; from pathlib import Path; \
    n = lambda d: re.split(r\"[=<>~;!@[ ]\", d, maxsplit=1)[0].strip().lower(); \
    proj = tomllib.loads(Path(\"pyproject.toml\").read_text())[\"project\"]; \
    deps = proj[\"dependencies\"]; \
    build = proj[\"optional-dependencies\"][\"image-build\"]; \
    build_names = {n(d) for d in build}; \
    assert {\"mkl\", \"mkl-devel\", \"meson-python\", \"meson\", \"ninja\", \"cython\", \"setuptools\", \"versioneer\"} <= build_names, build_names; \
    src_names = {\"numpy\", \"numexpr\", \"pandas\", \"brotli\"}; \
    src = [d for d in deps if n(d) in src_names]; \
    assert src_names <= {n(d) for d in src}, src_names - {n(d) for d in src}; \
    rest = [d for d in deps if n(d) not in src_names]; \
    numpy_reqs = [d for d in src if n(d) == \"numpy\"]; \
    numexpr_reqs = [d for d in src if n(d) == \"numexpr\"]; \
    pandas_reqs = [d for d in src if n(d) == \"pandas\"]; \
    brotli_reqs = [d for d in src if n(d) == \"brotli\"]; \
    assert brotli_reqs, \"brotli missing from project.dependencies\"; \
    after_numpy = numexpr_reqs + pandas_reqs; \
    assert numpy_reqs and numexpr_reqs and pandas_reqs, (numpy_reqs, numexpr_reqs, pandas_reqs); \
    Path(\"/tmp/requirements.txt\").write_text(\"\\n\".join(deps) + \"\\n\"); \
    Path(\"/tmp/requirements-rest.txt\").write_text(\"\\n\".join(rest) + \"\\n\"); \
    Path(\"/tmp/requirements-mkl-src.txt\").write_text(\"\\n\".join(src) + \"\\n\"); \
    Path(\"/tmp/requirements-mkl-numpy.txt\").write_text(\"\\n\".join(numpy_reqs) + \"\\n\"); \
    Path(\"/tmp/requirements-mkl-numexpr.txt\").write_text(\"\\n\".join(numexpr_reqs) + \"\\n\"); \
    Path(\"/tmp/requirements-mkl-pandas.txt\").write_text(\"\\n\".join(pandas_reqs) + \"\\n\"); \
    Path(\"/tmp/requirements-mkl-brotli.txt\").write_text(\"\\n\".join(brotli_reqs) + \"\\n\"); \
    Path(\"/tmp/requirements-mkl-after-numpy.txt\").write_text(\"\\n\".join(after_numpy) + \"\\n\"); \
    Path(\"/tmp/requirements-build.txt\").write_text(\"\\n\".join(build) + \"\\n\"); \
    Path(\"/tmp/requirements-backend.txt\").write_text(\"\\n\".join(tomllib.loads(Path(\"pyproject.toml\").read_text())[\"build-system\"][\"requires\"]) + \"\\n\")"'

# Build both CPython 3.14.10 ABIs + jemalloc + native libmpdec/libffi on Debian trixie.
# -march=native: build on the prod host that runs the image (same as MKL stack).
# GIL: --without-mimalloc so jemalloc owns process + object-arena malloc.
# FT: keep mimalloc for objects; still force-link jemalloc for side allocation.
# Jemalloc both ways: DT_NEEDED here + runtime LD_PRELOAD + /etc/ld.so.preload for wheels.
FROM debian:trixie-20261123 AS python-build
ENV PYTHON_VERSION=3.14.10 \
    MAKEFLAGS=-j40 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_WARN_SCRIPT_LOCATION=false \
    PIP_ROOT_USER_ACTION=ignore \
    PKG_CONFIG_PATH=/opt/zstd/lib/pkgconfig:/opt/mpdecimal/lib/pkgconfig:/opt/libffi/lib/pkgconfig:/opt/libffi/lib/x86_64-linux-gnu/pkgconfig

# Builder apt toolchain (compilers stay in python-build only). Clang 22 from trixie.
COPY services-conf/bake_clang_flags.sh /usr/local/lib/hpcperfstats/bake_clang_flags.sh
COPY services-conf/clang_march_native_probe.sh /usr/local/lib/hpcperfstats/clang_march_native_probe.sh
RUN chmod +x /usr/local/lib/hpcperfstats/bake_clang_flags.sh /usr/local/lib/hpcperfstats/clang_march_native_probe.sh
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  test "$(uname -m)" = "x86_64"; \
  apt-get update -y; \
  apt-get install -y --no-install-recommends \
    clang-22 llvm-22 lld-22 libclang-rt-22-dev gfortran \
    make libc6-dev ninja-build cmake pkg-config \
    curl ca-certificates autoconf bzip2 \
    libssl-dev libncursesw5-dev libsqlite3-dev \
    libreadline-dev libbz2-dev liblzma-dev tk-dev uuid-dev \
    libgdbm-dev libgdbm-compat-dev libnss3-dev libexpat1-dev \
    default-libmysqlclient-dev file binutils; \
  update-alternatives --install /usr/bin/clang clang /usr/bin/clang-22 100; \
  update-alternatives --install /usr/bin/clang++ clang++ /usr/bin/clang++-22 100; \
  update-alternatives --install /usr/bin/cc cc /usr/bin/clang-22 100; \
  update-alternatives --install /usr/bin/c++ c++ /usr/bin/clang++-22 100; \
  test -x /usr/lib/llvm-22/bin/ld.lld; \
  update-alternatives --install /usr/bin/ld.lld ld.lld /usr/lib/llvm-22/bin/ld.lld 100; \
  update-alternatives --install /usr/bin/lld lld /usr/lib/llvm-22/bin/ld.lld 100; \
  clang-22 --version | grep -q "clang version 22"; \
  /usr/lib/llvm-22/bin/ld.lld --version | grep -q "LLD 22"; \
  command -v llvm-ar-22 >/dev/null; \
  command -v llvm-ranlib-22 >/dev/null; \
  command -v llvm-nm-22 >/dev/null; \
  command -v llvm-profdata-22 >/dev/null; \
  update-alternatives --install /usr/bin/llvm-ar llvm-ar /usr/bin/llvm-ar-22 100; \
  update-alternatives --install /usr/bin/llvm-ranlib llvm-ranlib /usr/bin/llvm-ranlib-22 100; \
  update-alternatives --install /usr/bin/llvm-nm llvm-nm /usr/bin/llvm-nm-22 100; \
  update-alternatives --install /usr/bin/llvm-profdata llvm-profdata /usr/bin/llvm-profdata-22 100; \
  command -v llvm-ar >/dev/null; \
  command -v llvm-profdata >/dev/null; \
  apt-get clean; \
  rm -rf /var/lib/apt/lists/*'

ENV CC=clang-22 CXX=clang++-22 \
    AR=llvm-ar-22 RANLIB=llvm-ranlib-22 NM=llvm-nm-22 \
    HPC_CLANG_LD_PATH="--ld-path=/usr/lib/llvm-22/bin/ld.lld -Wno-unused-command-line-argument"

# Print out compiler platform detection (services-conf/clang_march_native_probe.sh).
RUN CC=clang-22 /bin/bash /usr/local/lib/hpcperfstats/clang_march_native_probe.sh

# jemalloc 5.4.0 (shared; keep default initial-exec TLS — do not disable it).
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  PAGE_SIZE="$(getconf PAGE_SIZE)"; \
  case "${PAGE_SIZE}" in \
    (*[!0-9]*|"") echo "bad PAGE_SIZE=${PAGE_SIZE}"; false ;; \
  esac; \
  LG_PAGE=0; N="${PAGE_SIZE}"; \
  while [ "$((N % 2))" -eq 0 ] && [ "${N}" -gt 1 ]; do N=$((N / 2)); LG_PAGE=$((LG_PAGE + 1)); done; \
  test "${N}" -eq 1; \
  test "$((1 << LG_PAGE))" -eq "${PAGE_SIZE}"; \
  echo "jemalloc --with-lg-page=${LG_PAGE} (PAGE_SIZE=${PAGE_SIZE})"; \
  curl -fsSL "https://github.com/jemalloc/jemalloc/releases/download/5.4.0/jemalloc-5.4.0.tar.bz2" \
    -o /tmp/jemalloc.tar.bz2; \
  echo "200776fac271093e7c2f21edd6d62657ecd2be578d9328633f2a86bfa6ef4f1d  /tmp/jemalloc.tar.bz2" | sha256sum -c -; \
  mkdir -p /usr/src/jemalloc; \
  tar -xjf /tmp/jemalloc.tar.bz2 -C /usr/src/jemalloc --strip-components=1; \
  rm -f /tmp/jemalloc.tar.bz2; \
  cd /usr/src/jemalloc; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  _cf_cfg="$(hpcperfstats_configure_cflags web/shared/jemalloc debian-lib)"; \
  _cf_bake="$(hpcperfstats_bake_cflags web/shared/jemalloc debian-lib)"; \
  _ld="${HPC_CLANG_LD_PATH}"; \
  CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_cfg}" CXXFLAGS="${_cf_cfg}" CPPFLAGS="-D_GNU_SOURCE" \
    ./configure --prefix=/opt/jemalloc --enable-shared --disable-static \
    --disable-stats --disable-fill --disable-debug --with-lg-page="${LG_PAGE}"; \
  make -j40 CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_bake}" CXXFLAGS="${_cf_bake}" LDFLAGS="${_ld}"; \
  make install CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_bake}" CXXFLAGS="${_cf_bake}" LDFLAGS="${_ld}"; \
  find /opt/jemalloc -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  echo "/opt/jemalloc/lib" > /etc/ld.so.conf.d/jemalloc.conf; \
  ldconfig; \
  rm -rf /usr/src/jemalloc'

# zlib-ng 2.3.3 (ZLIB_COMPAT → libz.so.1). CPython and source builds link this; no apt zlib*.
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  curl -fsSL "https://github.com/zlib-ng/zlib-ng/archive/refs/tags/2.3.3.tar.gz" \
    -o /tmp/zlib-ng.tar.gz; \
  echo "f9c65aa9c852eb8255b636fd9f07ce1c406f061ec19a2e7d508b318ca0c907d1  /tmp/zlib-ng.tar.gz" | sha256sum -c -; \
  mkdir -p /usr/src/zlib-ng; \
  tar -xzf /tmp/zlib-ng.tar.gz -C /usr/src/zlib-ng --strip-components=1; \
  rm -f /tmp/zlib-ng.tar.gz; \
  cd /usr/src/zlib-ng; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  _cf_bake="$(hpcperfstats_bake_cflags web/shared/zlib-ng debian-lib)"; \
  cmake -S . -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX=/opt/zlib-ng \
    -DCMAKE_INSTALL_LIBDIR=lib \
    -DZLIB_COMPAT=ON \
    -DZLIB_ENABLE_TESTS=OFF \
    -DZLIBNG_ENABLE_TESTS=OFF \
    -DWITH_GTEST=OFF \
    -DWITH_OPTIM=ON \
    -DWITH_NEW_STRATEGIES=ON \
    -DWITH_NATIVE_INSTRUCTIONS=ON \
    -DCMAKE_C_FLAGS="${_cf_bake} ${HPC_CLANG_LD_PATH}"; \
  cmake --build build -j40; \
  cmake --install build; \
  find /opt/zlib-ng -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  test -f /opt/zlib-ng/lib/libz.so || test -f /opt/zlib-ng/lib/libz.so.1; \
  echo "/opt/zlib-ng/lib" > /etc/ld.so.conf.d/zlib-ng.conf; \
  ldconfig; \
  rm -rf /usr/src/zlib-ng'

# zstd 1.6.0 (lib + CLI). Link gzip/zlib support to /opt/zlib-ng; no apt zstd.
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  curl -fsSL "https://github.com/facebook/zstd/releases/download/v1.6.0/zstd-1.6.0.tar.gz" \
    -o /tmp/zstd.tar.gz; \
  echo "2ba599ae2a257976278e7e71e998433a387bfd18aa7b78678229fd5d84f5e9b8  /tmp/zstd.tar.gz" | sha256sum -c -; \
  mkdir -p /usr/src/zstd; \
  tar -xzf /tmp/zstd.tar.gz -C /usr/src/zstd --strip-components=1; \
  rm -f /tmp/zstd.tar.gz; \
  cd /usr/src/zstd; \
  export PKG_CONFIG_PATH="/opt/zlib-ng/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"; \
  export CPPFLAGS="-I/opt/zlib-ng/include${CPPFLAGS:+ $CPPFLAGS}"; \
  export LDFLAGS="-L/opt/zlib-ng/lib -Wl,-rpath,/opt/zlib-ng/lib${LDFLAGS:+ $LDFLAGS}"; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  export MOREFLAGS="$(hpcperfstats_bake_cflags web/shared/zstd debian-lib) ${HPC_CLANG_LD_PATH}"; \
  make -j40 PREFIX=/opt/zstd HAVE_ZLIB=1; \
  make install PREFIX=/opt/zstd; \
  find /opt/zstd -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  test -x /opt/zstd/bin/zstd; \
  test -f /opt/zstd/lib/libzstd.so || test -f /opt/zstd/lib/libzstd.so.1; \
  ldd /opt/zstd/bin/zstd | grep '/opt/zlib-ng/.*libz'; \
  echo "/opt/zstd/lib" > /etc/ld.so.conf.d/zstd.conf; \
  ldconfig; \
  /opt/zstd/bin/zstd --version; \
  rm -rf /usr/src/zstd'

# mpdecimal 4.0.1 (x86_64 MACHINE=x64 → CONFIG_64 + ASM).
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  curl -fsSL "https://www.bytereef.org/software/mpdecimal/releases/mpdecimal-4.0.1.tar.gz" \
    -o /tmp/mpdecimal.tar.gz; \
  echo "96d33abb4bb0070c7be0fed4246cd38416188325f820468214471938545b1ac8  /tmp/mpdecimal.tar.gz" | sha256sum -c -; \
  mkdir -p /usr/src/mpdecimal; \
  tar -xzf /tmp/mpdecimal.tar.gz -C /usr/src/mpdecimal --strip-components=1; \
  rm -f /tmp/mpdecimal.tar.gz; \
  cd /usr/src/mpdecimal; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  _cf_cfg="$(hpcperfstats_configure_cflags web/shared/mpdecimal debian-lib) -DCONFIG_64 -DASM"; \
  _cf_bake="$(hpcperfstats_bake_cflags web/shared/mpdecimal debian-lib) -DCONFIG_64 -DASM"; \
  _ld="${HPC_CLANG_LD_PATH} -flto=thin"; \
  CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_cfg}" CXXFLAGS="${_cf_cfg}" \
    ./configure --prefix=/opt/mpdecimal MACHINE=x64 --disable-cxx; \
  make -j40 CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_bake}" CXXFLAGS="${_cf_bake}" LDFLAGS="${_ld}"; \
  make install CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_bake}" CXXFLAGS="${_cf_bake}" LDFLAGS="${_ld}"; \
  find /opt/mpdecimal -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  echo "/opt/mpdecimal/lib" > /etc/ld.so.conf.d/mpdecimal.conf; \
  ldconfig; \
  rm -rf /usr/src/mpdecimal'

# libffi 3.8.1 (--with-gcc-arch=native).
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  curl -fsSL "https://github.com/libffi/libffi/releases/download/v3.8.1/libffi-3.8.1.tar.gz" \
    -o /tmp/libffi.tar.gz; \
  echo "81e879c094cc5ec3186c48510c6385ac6b3e866192e8bc71a35245703757ee40  /tmp/libffi.tar.gz" | sha256sum -c -; \
  mkdir -p /usr/src/libffi; \
  tar -xzf /tmp/libffi.tar.gz -C /usr/src/libffi --strip-components=1; \
  rm -f /tmp/libffi.tar.gz; \
  cd /usr/src/libffi; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  _cf_cfg="$(hpcperfstats_configure_cflags web/shared/libffi debian-lib)"; \
  _cf_bake="$(hpcperfstats_bake_cflags web/shared/libffi debian-lib)"; \
  _ld="${HPC_CLANG_LD_PATH}"; \
  CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_cfg}" CXXFLAGS="${_cf_cfg}" \
    ./configure --prefix=/opt/libffi --with-gcc-arch=native --disable-static --enable-shared; \
  make -j40 CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_bake}" CXXFLAGS="${_cf_bake}" LDFLAGS="${_ld}"; \
  make install CC="${CC}" CXX="${CXX}" AR="${AR}" RANLIB="${RANLIB}" NM="${NM}" \
    CFLAGS="${_cf_bake}" CXXFLAGS="${_cf_bake}" LDFLAGS="${_ld}"; \
  find /opt/libffi -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  if [ -d /opt/libffi/lib/x86_64-linux-gnu ]; then \
    echo "/opt/libffi/lib/x86_64-linux-gnu" > /etc/ld.so.conf.d/libffi.conf; \
  else \
    echo "/opt/libffi/lib" > /etc/ld.so.conf.d/libffi.conf; \
  fi; \
  ldconfig; \
  rm -rf /usr/src/libffi'

# GIL CPython 3.14.10 (--without-mimalloc; force-link jemalloc).
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  curl -fsSL "https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tgz" \
    -o /tmp/Python.tgz; \
  echo "9e4996c19ae5a3df31f10c37723661f71d3455d73bd005f79df7098e5cc13192  /tmp/Python.tgz" | sha256sum -c -; \
  mkdir -p /usr/src/python; \
  tar -xzf /tmp/Python.tgz -C /usr/src/python --strip-components=1; \
  rm -f /tmp/Python.tgz; \
  cd /usr/src/python; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  hpcperfstats_ensure_web_gil_cpython_link_dirs; \
  _py_cfg="$(hpcperfstats_configure_cflags web/gil/cpython debian-lib)"; \
  export PKG_CONFIG_PATH="/opt/zstd/lib/pkgconfig:/opt/zlib-ng/lib/pkgconfig:/opt/mpdecimal/lib/pkgconfig:/opt/libffi/lib/pkgconfig:/opt/libffi/lib/x86_64-linux-gnu/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"; \
  export CPPFLAGS="-I/opt/zstd/include -I/opt/zlib-ng/include${CPPFLAGS:+ $CPPFLAGS}"; \
  export CFLAGS="${_py_cfg}" CXXFLAGS="${_py_cfg}" OPT="-O2 -g0"; \
  LIBFFI_LIBDIR="/opt/libffi/lib"; \
  if [ -d /opt/libffi/lib/x86_64-linux-gnu ]; then LIBFFI_LIBDIR="/opt/libffi/lib/x86_64-linux-gnu"; fi; \
  export LIBFFI_CFLAGS="-I/opt/libffi/include" LIBFFI_LIBS="-L${LIBFFI_LIBDIR} -lffi"; \
  export LDFLAGS="-L/opt/zstd/lib -L/opt/zlib-ng/lib -L/opt/jemalloc/lib -L/opt/mpdecimal/lib -L${LIBFFI_LIBDIR} -Wl,-rpath,/opt/zstd/lib -Wl,-rpath,/opt/zlib-ng/lib -Wl,-rpath,/opt/jemalloc/lib -Wl,-rpath,/opt/mpdecimal/lib -Wl,-rpath,${LIBFFI_LIBDIR} -Wl,-rpath,/opt/python3.14/lib -Wl,--no-as-needed -ljemalloc -Wl,--as-needed ${HPC_CLANG_LD_PATH}"; \
  ./configure \
    --prefix=/opt/python3.14 \
    --enable-shared \
    $(hpcperfstats_cpython_enable_optimizations_for_configure) \
    --with-lto \
    --with-ensurepip=install \
    --with-system-libmpdec \
    --without-static-libpython \
    --disable-test-modules \
    --without-mimalloc; \
  hpcperfstats_cpython_make_install web/gil/cpython 40; \
  ln -sf python3.14 /opt/python3.14/bin/python3; \
  ln -sf pip3.14 /opt/python3.14/bin/pip3; \
  /opt/python3.14/bin/python3.14 -c "import sysconfig; assert int(sysconfig.get_config_var(\"Py_GIL_DISABLED\") or 0) == 0"; \
  ldd /opt/python3.14/bin/python3.14 | grep libjemalloc; \
  ldd /opt/python3.14/lib/libpython3.14.so | grep libjemalloc; \
  zlib_so="$(find /opt/python3.14 -name 'zlib*.so' -type f | head -1)"; \
  test -n "$zlib_so"; \
  ldd "$zlib_so" | grep '/opt/zlib-ng/.*libz'; \
  decimal_so="$(find /opt/python3.14 -name '_decimal*.so' -type f | head -1)"; \
  test -n "$decimal_so"; \
  ldd "$decimal_so" | grep libmpdec; \
  ctypes_so="$(find /opt/python3.14 -name '_ctypes*.so' -type f | head -1)"; \
  test -n "$ctypes_so"; \
  ldd "$ctypes_so" | grep '/opt/libffi/.*libffi'; \
  zstd_so="$(find /opt/python3.14 -name '_zstd*.so' -type f | head -1)"; \
  test -n "$zstd_so"; \
  ldd "$zstd_so" | grep '/opt/zstd/.*libzstd'; \
  /opt/python3.14/bin/python3.14 -c "import zlib; v=getattr(zlib,\"ZLIB_RUNTIME_VERSION\",zlib.ZLIB_VERSION); assert \"zlib-ng\" in str(v).lower(), v"; \
  /opt/python3.14/bin/python3.14 -c "import _zstd, compression.zstd as z; assert _zstd.zstd_version.startswith(\"1.6.\"), _zstd.zstd_version"; \
  find /opt/python3.14 -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  mkdir -p /usr/local/bin /usr/local/lib; \
  ln -sfn /opt/python3.14/bin/python3 /usr/local/bin/python3; \
  ln -sfn /opt/python3.14/bin/python3.14 /usr/local/bin/python3.14; \
  ln -sfn /opt/python3.14/bin/pip3 /usr/local/bin/pip3; \
  ln -sfn /opt/python3.14/bin/pip3.14 /usr/local/bin/pip3.14; \
  for so in /opt/python3.14/lib/libpython3.14.so*; do ln -sfn "$so" "/usr/local/lib/${so##*/}"; done; \
  echo "/opt/python3.14/lib" > /etc/ld.so.conf.d/python314.conf; \
  ldconfig; \
  for bin in /opt/python3.14/bin/python3.14 /opt/python3.14/lib/libpython3.14.so /opt/jemalloc/lib/libjemalloc.so.2; do \
    file -b "$bin" | grep -qi "not stripped" && { echo "unstripped $bin"; false; }; \
    if readelf -S "$bin" | grep -q "\.debug_info"; then echo "debug_info $bin"; false; fi; \
  done; \
  rm -rf /usr/src/python'

# Free-threaded CPython 3.14.10 (mimalloc required; still force-link jemalloc).
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  curl -fsSL "https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tgz" \
    -o /tmp/Python.tgz; \
  echo "9e4996c19ae5a3df31f10c37723661f71d3455d73bd005f79df7098e5cc13192  /tmp/Python.tgz" | sha256sum -c -; \
  mkdir -p /usr/src/python; \
  tar -xzf /tmp/Python.tgz -C /usr/src/python --strip-components=1; \
  rm -f /tmp/Python.tgz; \
  cd /usr/src/python; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  hpcperfstats_ensure_web_ft_cpython_link_dirs; \
  _py_cfg="$(hpcperfstats_configure_cflags web/ft/cpython debian-lib)"; \
  export PKG_CONFIG_PATH="/opt/zstd/lib/pkgconfig:/opt/zlib-ng/lib/pkgconfig:/opt/mpdecimal/lib/pkgconfig:/opt/libffi/lib/pkgconfig:/opt/libffi/lib/x86_64-linux-gnu/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"; \
  export CPPFLAGS="-I/opt/zstd/include -I/opt/zlib-ng/include${CPPFLAGS:+ $CPPFLAGS}"; \
  export CFLAGS="${_py_cfg}" CXXFLAGS="${_py_cfg}" OPT="-O2 -g0"; \
  LIBFFI_LIBDIR="/opt/libffi/lib"; \
  if [ -d /opt/libffi/lib/x86_64-linux-gnu ]; then LIBFFI_LIBDIR="/opt/libffi/lib/x86_64-linux-gnu"; fi; \
  export LIBFFI_CFLAGS="-I/opt/libffi/include" LIBFFI_LIBS="-L${LIBFFI_LIBDIR} -lffi"; \
  export LDFLAGS="-L/opt/zstd/lib -L/opt/zlib-ng/lib -L/opt/jemalloc/lib -L/opt/mpdecimal/lib -L${LIBFFI_LIBDIR} -Wl,-rpath,/opt/zstd/lib -Wl,-rpath,/opt/zlib-ng/lib -Wl,-rpath,/opt/jemalloc/lib -Wl,-rpath,/opt/mpdecimal/lib -Wl,-rpath,${LIBFFI_LIBDIR} -Wl,-rpath,/opt/python3.14t/lib -Wl,--no-as-needed -ljemalloc -Wl,--as-needed ${HPC_CLANG_LD_PATH}"; \
  ./configure \
    --prefix=/opt/python3.14t \
    --enable-shared \
    $(hpcperfstats_cpython_enable_optimizations_for_configure) \
    --with-lto \
    --with-ensurepip=install \
    --with-system-libmpdec \
    --without-static-libpython \
    --disable-test-modules \
    --disable-gil; \
  hpcperfstats_cpython_make_install web/ft/cpython 40; \
  ln -sf python3.14t /opt/python3.14t/bin/python; \
  ln -sf python3.14t /opt/python3.14t/bin/python3; \
  ln -sf pip3.14t /opt/python3.14t/bin/pip3; \
  /opt/python3.14t/bin/python3.14t -c "import sysconfig; assert int(sysconfig.get_config_var(\"Py_GIL_DISABLED\") or 0) == 1"; \
  ldd /opt/python3.14t/bin/python3.14t | grep libjemalloc; \
  (ldd /opt/python3.14t/lib/libpython3.14t.so 2>/dev/null || ldd /opt/python3.14t/lib/libpython3.14.so) | grep libjemalloc; \
  zlib_so="$(find /opt/python3.14t -name 'zlib*.so' -type f | head -1)"; \
  test -n "$zlib_so"; \
  ldd "$zlib_so" | grep '/opt/zlib-ng/.*libz'; \
  decimal_so="$(find /opt/python3.14t -name '_decimal*.so' -type f | head -1)"; \
  test -n "$decimal_so"; \
  ldd "$decimal_so" | grep libmpdec; \
  ctypes_so="$(find /opt/python3.14t -name '_ctypes*.so' -type f | head -1)"; \
  test -n "$ctypes_so"; \
  ldd "$ctypes_so" | grep '/opt/libffi/.*libffi'; \
  zstd_so="$(find /opt/python3.14t -name '_zstd*.so' -type f | head -1)"; \
  test -n "$zstd_so"; \
  ldd "$zstd_so" | grep '/opt/zstd/.*libzstd'; \
  /opt/python3.14t/bin/python3.14t -c "import zlib; v=getattr(zlib,\"ZLIB_RUNTIME_VERSION\",zlib.ZLIB_VERSION); assert \"zlib-ng\" in str(v).lower(), v"; \
  /opt/python3.14t/bin/python3.14t -c "import _zstd, compression.zstd as z; assert _zstd.zstd_version.startswith(\"1.6.\"), _zstd.zstd_version"; \
  find /opt/python3.14t -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  echo "/opt/python3.14t/lib" > /etc/ld.so.conf.d/python314t.conf; \
  ldconfig; \
  for bin in /opt/python3.14t/bin/python3.14t /opt/jemalloc/lib/libjemalloc.so.2 /opt/mpdecimal/lib/libmpdec.so /opt/libffi/lib/libffi.so; do \
    [ -e "$bin" ] || bin="$(ls ${bin}* 2>/dev/null | head -1)"; \
    file -b "$bin" | grep -qi "not stripped" && { echo "unstripped $bin"; false; }; \
    if readelf -S "$bin" 2>/dev/null | grep -q "\.debug_info"; then echo "debug_info $bin"; false; fi; \
  done; \
  rm -rf /usr/src/python'

# Prefix bins must be on PATH so image-build console scripts (cython, meson,
# ninja) are visible to Meson under --no-build-isolation. Symlinking only
# python3/pip3 into /usr/local/bin is not enough. Per-ABI pip/MKL RUNs still
# prepend that ABI's /opt/.../bin so Meson does not mix GIL and FT cython.
ENV PATH=/usr/local/bin:/opt/zstd/bin:/opt/python3.14/bin:/opt/python3.14t/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin

WORKDIR /home/hpcperfstats

# Dual-ABI pip/MKL stack (moved from runtime): image-build -> MKL source
# numpy/numexpr/pandas -> rest wheels. Source builds also force-link jemalloc.
# Buildah keys COPY --from on content, so pyproject.toml edits outside the
# dependency tables (ruff, pytest, packaging) keep every layer below cached.
COPY --from=python-requirements /tmp/requirements*.txt /tmp/

# 2) GIL image-build wheels only (MKL + toolchain).
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  export PATH="/opt/python3.14/bin:/usr/local/bin:/opt/zstd/bin:${PATH}"; \
  python3 -m pip install --no-cache-dir --upgrade pip; \
  python3 -m pip install --no-cache-dir -r /tmp/requirements-build.txt -r /tmp/requirements-backend.txt; \
  test "$(command -v cython)" = "/opt/python3.14/bin/cython"; \
  if command -v cython3 >/dev/null 2>&1; then \
    test "$(command -v cython3)" = "/opt/python3.14/bin/cython3"; \
  fi; \
  cython -V'

# 3) GIL source-build against MKL (before rest): numpy, numexpr+VML, pandas, brotli.
# mkl 2026+ wheels install shared libs under sysconfig data/lib (no Python package).
# np.show_config() prints and returns None by default — use mode=dicts for assert.
# numexpr VML requires site.cfg in the sdist tree (setup.py sets USE_VML).
# GNU ld -lmkl_rt needs unversioned libmkl_rt.so; pip mkl wheels often ship only .so.N.
# -march=native: images are built on the prod host that runs them (not portable).
# pandas meson generate_version.py imports versioneer (image-build extra).
# numexpr and pandas --no-deps: without it, pip resolves numpy>=… and replaces
# the MKL source build with a manylinux OpenBLAS wheel (same version string).
# python-dateutil (+ six) come from project.dependencies via the rest RUN.
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  hpcperfstats_ensure_web_gil_optimization_stack_link_dirs; \
  _opt_stack_cf="$(hpcperfstats_bake_cflags web/gil/optimization-stack debian-lib)"; \
  export PATH="/opt/python3.14/bin:/usr/local/bin:/opt/zstd/bin:${PATH}"; \
  test "$(command -v cython)" = "/opt/python3.14/bin/cython"; \
  if command -v cython3 >/dev/null 2>&1; then \
    test "$(command -v cython3)" = "/opt/python3.14/bin/cython3"; \
  fi; \
  MKLROOT="$(python3 -c "import sysconfig; from pathlib import Path; r=Path(sysconfig.get_path(\"data\")); assert list((r/\"lib\"/\"pkgconfig\").glob(\"mkl-*.pc\")), r; assert list((r/\"lib\").glob(\"libmkl_rt.so*\")), r; assert (r/\"include\"/\"mkl.h\").is_file() or list((r/\"include\").rglob(\"mkl.h\")), r; print(r)")"; \
  export MKLROOT PKG_CONFIG_PATH="${MKLROOT}/lib/pkgconfig" LD_LIBRARY_PATH="${MKLROOT}/lib"; \
  shopt -s nullglob; \
  if [ ! -e "${MKLROOT}/lib/libmkl_rt.so" ]; then \
    _mkl_vers=("${MKLROOT}"/lib/libmkl_rt.so.*); \
    test "${#_mkl_vers[@]}" -ge 1; \
    ln -s "${_mkl_vers[0]##*/}" "${MKLROOT}/lib/libmkl_rt.so"; \
  fi; \
  test -e "${MKLROOT}/lib/libmkl_rt.so"; \
  _PY_LIB="/opt/python3.14/lib"; \
  echo "${MKLROOT}/lib" > /etc/ld.so.conf.d/mkl-gil.conf; \
  echo "${_PY_LIB}" >> /etc/ld.so.conf.d/mkl-gil.conf; \
  shopt -s nullglob; \
  for _lib in "${MKLROOT}"/lib/libmkl*.so* "${MKLROOT}"/lib/libiomp5.so* "${MKLROOT}"/lib/libtbb*.so*; do \
    _b="${_lib##*/}"; \
    [ -e "${_PY_LIB}/${_b}" ] || ln -sf "${_lib}" "${_PY_LIB}/${_b}"; \
  done; \
  shopt -u nullglob; \
  ldconfig; \
  export LD_LIBRARY_PATH="${MKLROOT}/lib:${_PY_LIB}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"; \
  export LIBRARY_PATH="${MKLROOT}/lib${LIBRARY_PATH:+:${LIBRARY_PATH}}"; \
  export LDFLAGS="${LDFLAGS:+${LDFLAGS} }-L${MKLROOT}/lib -Wl,-rpath,${MKLROOT}/lib -L/opt/zlib-ng/lib -Wl,-rpath,/opt/zlib-ng/lib -L/opt/jemalloc/lib -Wl,-rpath,/opt/jemalloc/lib -Wl,--no-as-needed -lmkl_rt -ljemalloc -Wl,--as-needed ${HPC_CLANG_LD_PATH}"; \
  export CFLAGS="${CFLAGS:+${CFLAGS} }${_opt_stack_cf} -I/opt/zlib-ng/include" \
    CXXFLAGS="${CXXFLAGS:+${CXXFLAGS} }${_opt_stack_cf} -I/opt/zlib-ng/include" \
    FFLAGS="${FFLAGS:+${FFLAGS} }${_opt_stack_cf}"; \
  python3 -m pip install --no-cache-dir --no-build-isolation --force-reinstall \
    --no-binary numpy \
    --config-settings=setup-args=-Dblas=mkl \
    --config-settings=setup-args=-Dlapack=mkl \
    --config-settings=setup-args=-Dcpu-baseline=native \
    --config-settings=setup-args=-Dcpu-dispatch=max \
    -r /tmp/requirements-mkl-numpy.txt; \
  python3 -c "import numpy as np; c=np.show_config(mode=\"dicts\"); assert \"mkl\" in str(c).lower(), c"; \
  rm -rf /tmp/numexpr-dl /tmp/numexpr-src; mkdir -p /tmp/numexpr-dl /tmp/numexpr-src; \
  python3 -m pip download --no-cache-dir --no-binary=:all: --no-deps \
    --no-build-isolation -d /tmp/numexpr-dl \
    -r /tmp/requirements-mkl-numexpr.txt; \
  shopt -s nullglob; \
  _ne_tars=(/tmp/numexpr-dl/numexpr-*.tar.gz); \
  test "${#_ne_tars[@]}" -eq 1; \
  tar -xzf "${_ne_tars[0]}" -C /tmp/numexpr-src; \
  _ne_srcs=(/tmp/numexpr-src/numexpr-*); \
  test "${#_ne_srcs[@]}" -eq 1; \
  NUMEXPR_SRC="${_ne_srcs[0]}"; \
  printf "%s\n" "[mkl]" "include_dirs = ${MKLROOT}/include" \
    "library_dirs = ${MKLROOT}/lib" "libraries = mkl_rt" > "${NUMEXPR_SRC}/site.cfg"; \
  python3 -m pip install --no-cache-dir --no-build-isolation --force-reinstall --no-deps \
    "${NUMEXPR_SRC}"; \
  python3 -c "import numexpr as ne; assert ne.use_vml is True, (ne.use_vml, getattr(ne, \"get_vml_version\", lambda: None)())"; \
  python3 -c "import numpy as np; c=np.show_config(mode=\"dicts\"); assert \"mkl\" in str(c).lower(), c"; \
  python3 -m pip install --no-cache-dir --no-build-isolation --force-reinstall --no-deps \
    --no-binary pandas \
    -r /tmp/requirements-mkl-pandas.txt; \
  python3 -c "import numpy as np; c=np.show_config(mode=\"dicts\"); assert \"mkl\" in str(c).lower(), c"; \
  python3 -m pip install --no-cache-dir --no-build-isolation --force-reinstall --no-deps \
    --no-binary brotli \
    -r /tmp/requirements-mkl-brotli.txt; \
  python3 -c "import brotli; p=brotli.compress(b\"hps\", quality=11); assert brotli.decompress(p)==b\"hps\""'


# 4) GIL rest wheels (Bokeh/contourpy see MKL numpy; constraint blocks wheel upgrades).
# python-dateutil is here; import pandas only after rest (needs dateutil).
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  python3 -m pip install --no-cache-dir --constraint /tmp/requirements-mkl-src.txt \
    -r /tmp/requirements-rest.txt; \
  python3 -c "import pandas as pd; assert pd.__version__"'

# 5) Free-threaded image-build wheels only (pip already from --with-ensurepip=install).
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  export PATH="/opt/python3.14t/bin:/usr/local/bin:/opt/zstd/bin:${PATH}"; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir --upgrade pip; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir -r /tmp/requirements-build.txt -r /tmp/requirements-backend.txt; \
  test "$(command -v cython)" = "/opt/python3.14t/bin/cython"; \
  if command -v cython3 >/dev/null 2>&1; then \
    test "$(command -v cython3)" = "/opt/python3.14t/bin/cython3"; \
  fi; \
  cython -V'

# 6) Free-threaded source-build + ldconfig (numpy, numexpr+VML, pandas, brotli).
# Same as GIL: MKLROOT is sysconfig data prefix; numexpr VML via injected site.cfg.
# -march=native: prod-host builds only (same as GIL compile RUN).
# numexpr/pandas --no-deps: same MKL-numpy preservation as GIL (dateutil via rest).
RUN \
  /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  . /usr/local/lib/hpcperfstats/bake_clang_flags.sh; \
  hpcperfstats_ensure_web_ft_optimization_stack_link_dirs; \
  _opt_stack_cf="$(hpcperfstats_bake_cflags web/ft/optimization-stack debian-lib)"; \
  export PATH="/opt/python3.14t/bin:/usr/local/bin:/opt/zstd/bin:${PATH}"; \
  test "$(command -v cython)" = "/opt/python3.14t/bin/cython"; \
  if command -v cython3 >/dev/null 2>&1; then \
    test "$(command -v cython3)" = "/opt/python3.14t/bin/cython3"; \
  fi; \
  MKLROOT_T="$(/opt/python3.14t/bin/python3.14t -c "import sysconfig; from pathlib import Path; r=Path(sysconfig.get_path(\"data\")); assert list((r/\"lib\"/\"pkgconfig\").glob(\"mkl-*.pc\")), r; assert list((r/\"lib\").glob(\"libmkl_rt.so*\")), r; assert (r/\"include\"/\"mkl.h\").is_file() or list((r/\"include\").rglob(\"mkl.h\")), r; print(r)")"; \
  export MKLROOT="${MKLROOT_T}" PKG_CONFIG_PATH="${MKLROOT_T}/lib/pkgconfig" LD_LIBRARY_PATH="${MKLROOT_T}/lib"; \
  shopt -s nullglob; \
  if [ ! -e "${MKLROOT_T}/lib/libmkl_rt.so" ]; then \
    _mkl_vers=("${MKLROOT_T}"/lib/libmkl_rt.so.*); \
    test "${#_mkl_vers[@]}" -ge 1; \
    ln -s "${_mkl_vers[0]##*/}" "${MKLROOT_T}/lib/libmkl_rt.so"; \
  fi; \
  test -e "${MKLROOT_T}/lib/libmkl_rt.so"; \
  _PY_LIB="/opt/python3.14t/lib"; \
  echo "${MKLROOT_T}/lib" > /etc/ld.so.conf.d/mkl-ft.conf; \
  echo "${_PY_LIB}" >> /etc/ld.so.conf.d/mkl-ft.conf; \
  shopt -s nullglob; \
  for _lib in "${MKLROOT_T}"/lib/libmkl*.so* "${MKLROOT_T}"/lib/libiomp5.so* "${MKLROOT_T}"/lib/libtbb*.so*; do \
    _b="${_lib##*/}"; \
    [ -e "${_PY_LIB}/${_b}" ] || ln -sf "${_lib}" "${_PY_LIB}/${_b}"; \
  done; \
  shopt -u nullglob; \
  ldconfig; \
  export LD_LIBRARY_PATH="${MKLROOT_T}/lib:${_PY_LIB}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"; \
  export LIBRARY_PATH="${MKLROOT_T}/lib${LIBRARY_PATH:+:${LIBRARY_PATH}}"; \
  export LDFLAGS="${LDFLAGS:+${LDFLAGS} }-L${MKLROOT_T}/lib -Wl,-rpath,${MKLROOT_T}/lib -L/opt/zlib-ng/lib -Wl,-rpath,/opt/zlib-ng/lib -L/opt/jemalloc/lib -Wl,-rpath,/opt/jemalloc/lib -Wl,--no-as-needed -lmkl_rt -ljemalloc -Wl,--as-needed ${HPC_CLANG_LD_PATH}"; \
  export CFLAGS="${CFLAGS:+${CFLAGS} }${_opt_stack_cf} -I/opt/zlib-ng/include" \
    CXXFLAGS="${CXXFLAGS:+${CXXFLAGS} }${_opt_stack_cf} -I/opt/zlib-ng/include" \
    FFLAGS="${FFLAGS:+${FFLAGS} }${_opt_stack_cf}"; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir --no-build-isolation --force-reinstall \
    --no-binary numpy \
    --config-settings=setup-args=-Dblas=mkl \
    --config-settings=setup-args=-Dlapack=mkl \
    --config-settings=setup-args=-Dcpu-baseline=native \
    --config-settings=setup-args=-Dcpu-dispatch=max \
    -r /tmp/requirements-mkl-numpy.txt; \
  /opt/python3.14t/bin/python3.14t -c "import numpy as np; c=np.show_config(mode=\"dicts\"); assert \"mkl\" in str(c).lower(), c"; \
  rm -rf /tmp/numexpr-dl-t /tmp/numexpr-src-t; mkdir -p /tmp/numexpr-dl-t /tmp/numexpr-src-t; \
  /opt/python3.14t/bin/python3.14t -m pip download --no-cache-dir --no-binary=:all: \
    --no-deps --no-build-isolation \
    -d /tmp/numexpr-dl-t -r /tmp/requirements-mkl-numexpr.txt; \
  shopt -s nullglob; \
  _ne_tars=(/tmp/numexpr-dl-t/numexpr-*.tar.gz); \
  test "${#_ne_tars[@]}" -eq 1; \
  tar -xzf "${_ne_tars[0]}" -C /tmp/numexpr-src-t; \
  _ne_srcs=(/tmp/numexpr-src-t/numexpr-*); \
  test "${#_ne_srcs[@]}" -eq 1; \
  NUMEXPR_SRC="${_ne_srcs[0]}"; \
  printf "%s\n" "[mkl]" "include_dirs = ${MKLROOT_T}/include" \
    "library_dirs = ${MKLROOT_T}/lib" "libraries = mkl_rt" > "${NUMEXPR_SRC}/site.cfg"; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir --no-build-isolation \
    --force-reinstall --no-deps "${NUMEXPR_SRC}"; \
  /opt/python3.14t/bin/python3.14t -c "import numexpr as ne; assert ne.use_vml is True, (ne.use_vml, getattr(ne, \"get_vml_version\", lambda: None)())"; \
  /opt/python3.14t/bin/python3.14t -c "import numpy as np; c=np.show_config(mode=\"dicts\"); assert \"mkl\" in str(c).lower(), c"; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir --no-build-isolation --force-reinstall --no-deps \
    --no-binary pandas \
    -r /tmp/requirements-mkl-pandas.txt; \
  /opt/python3.14t/bin/python3.14t -c "import numpy as np; c=np.show_config(mode=\"dicts\"); assert \"mkl\" in str(c).lower(), c"; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir --no-build-isolation --force-reinstall --no-deps \
    --no-binary brotli \
    -r /tmp/requirements-mkl-brotli.txt; \
  /opt/python3.14t/bin/python3.14t -c "import brotli; p=brotli.compress(b\"hps\", quality=11); assert brotli.decompress(p)==b\"hps\""'


# 7) Free-threaded rest wheels (dateutil then import pandas, same as GIL).
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir \
    --constraint /tmp/requirements-mkl-src.txt \
    -r /tmp/requirements-rest.txt; \
  /opt/python3.14t/bin/python3.14t -c "import pandas as pd; assert pd.__version__"'

# 8) psycopg C implementation for both ABIs. PyPI has no cp314t psycopg-binary
# wheel, so plain psycopg ran its ctypes libpq wrapper on 3.14t. psycopg-c
# (pin = the project psycopg pin) compiles from its sdist .c files, generated
# with Cython freethreading_compatible (Py_MOD_GIL_NOT_USED). The build fails
# unless each ABI loads impl c; libpq-dev stays in python-build (runtime libpq5).
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  apt-get update -y; \
  apt-get install -y --no-install-recommends libpq-dev; \
  grep -E "^psycopg==" /tmp/requirements-rest.txt \
    | sed "s/^psycopg==/psycopg-c==/" > /tmp/psycopg-c-requirements.txt; \
  test "$(wc -l < /tmp/psycopg-c-requirements.txt)" -eq 1; \
  export CFLAGS="-O2 -march=native -mtune=native -g0"; \
  python3 -m pip install --no-cache-dir --no-binary psycopg-c \
    -r /tmp/psycopg-c-requirements.txt; \
  /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir --no-binary psycopg-c \
    -r /tmp/psycopg-c-requirements.txt; \
  python3 -W error::RuntimeWarning -c "import psycopg; assert psycopg.pq.__impl__ == \"c\", psycopg.pq.__impl__; assert psycopg.pq.version() > 0"; \
  /opt/python3.14t/bin/python3.14t -W error::RuntimeWarning -c "import sys, psycopg; assert psycopg.pq.__impl__ == \"c\", psycopg.pq.__impl__; assert psycopg.pq.version() > 0; assert sys._is_gil_enabled() is False"; \
  rm -f /tmp/psycopg-c-requirements.txt; \
  apt-get clean; \
  rm -rf /var/lib/apt/lists/*'

# Install pyinstrument into the GIL prefix (operator CPU profiler).
RUN /bin/bash -o pipefail -c 'python3 -m pip install --no-cache-dir pyinstrument'

# TEMPORARY: cargo pin of py-spy 0.4.2 + PR #860 (ee757909) until official >0.4.2
# advertises libpython3.14t. Drop this RUN, the dump-smoke RUN, and rustup when
# that wheel exists. rustup 1.88.0 stays in python-build only (not COPY'd).
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  apt-get update -y; \
  apt-get install -y --no-install-recommends libunwind-dev; \
  curl -fsSL https://sh.rustup.rs -o /tmp/rustup-init.sh; \
  sh /tmp/rustup-init.sh -y --default-toolchain 1.88.0 --profile minimal; \
  rm -f /tmp/rustup-init.sh; \
  . "$HOME/.cargo/env"; \
  rustc --version | grep -F "rustc 1.88.0"; \
  curl -fsSL https://github.com/honglei/py-spy/archive/ee757909a5698526a7df04687ecbe6d4daad5f8b.tar.gz \
    -o /tmp/py-spy.tar.gz; \
  echo "aad4fc01436299b68001120c414d15e88b6c9c53270ea9f9a31ffb060604adce  /tmp/py-spy.tar.gz" | sha256sum -c -; \
  mkdir -p /usr/src/py-spy; \
  tar -xzf /tmp/py-spy.tar.gz -C /usr/src/py-spy --strip-components=1; \
  rm -f /tmp/py-spy.tar.gz; \
  cd /usr/src/py-spy; \
  export CC="${CC:-clang-22}" CXX="${CXX:-clang++-22}"; \
  command -v "${CC}"; \
  cargo build --release --locked; \
  install -m 0755 target/release/py-spy /opt/python3.14/bin/py-spy; \
  test -x /opt/python3.14/bin/py-spy; \
  /opt/python3.14/bin/py-spy --version; \
  rm -rf /usr/src/py-spy "$HOME/.cargo" "$HOME/.rustup"; \
  apt-get clean; \
  rm -rf /var/lib/apt/lists/*'

# Uninstall image-build-only toolchain/devel from both ABIs after all pip layers
# (image-build + MKL source numpy/numexpr/pandas/brotli + rest wheels +
# pyinstrument).
# Keep: cython (operator); mkl + OpenMP/TBB/UR runtime; setuptools/wheel/packaging
# (packaging is a runtime dep of bokeh; setuptools/wheel stay for pip tooling).
# Prune: meson/meson-python/ninja/versioneer/pyproject-metadata (build backends)
# and mkl-include/mkl-devel/tbb-devel (compile headers only).
# Rest project.dependencies do not require any pruned package.
# Prune compile leftovers under /opt so hpcperfstats-base never inherits src/build trees.
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  python3 -m pip uninstall -y \
    meson meson-python ninja versioneer pyproject-metadata \
    mkl-devel mkl-include tbb-devel || true; \
  /opt/python3.14t/bin/python3.14t -m pip uninstall -y \
    meson meson-python ninja versioneer pyproject-metadata \
    mkl-devel mkl-include tbb-devel || true; \
  test "$(command -v cython)" = "/opt/python3.14/bin/cython"; \
  test -x /opt/python3.14t/bin/cython; \
  python3 -m pip cache purge; \
  /opt/python3.14t/bin/python3.14t -m pip cache purge; \
  for root in /opt/jemalloc /opt/zlib-ng /opt/zstd /opt/mpdecimal /opt/libffi /opt/python3.14 /opt/python3.14t; do \
    find "$root" -type f | while read -r f; do file -b "$f" | grep -q ELF && strip --strip-unneeded "$f" || true; done; \
  done; \
  for bin in /opt/python3.14/bin/python3.14 /opt/python3.14t/bin/python3.14t /opt/jemalloc/lib/libjemalloc.so.2; do \
    file -b "$bin" | grep -qi "not stripped" && { echo "unstripped $bin"; false; }; \
    if readelf -S "$bin" | grep -q "\.debug_info"; then echo "debug_info $bin"; false; fi; \
  done; \
  for root in /opt/jemalloc /opt/zlib-ng /opt/zstd /opt/mpdecimal /opt/libffi; do \
    find "$root" -type f \( -name "*.a" -o -name "*.la" -o -name "CMakeCache.txt" \) -delete; \
    find "$root" -type d \( -name build -o -name CMakeFiles -o -name .libs \) -prune -exec rm -rf {} + 2>/dev/null || true; \
  done; \
  if find /usr/src -mindepth 1 -print -quit 2>/dev/null | grep -q .; then \
    echo "leftover /usr/src compile tree would risk leaking into later stages"; find /usr/src -maxdepth 2; false; \
  fi; \
  test ! -d /usr/src/zlib-ng; \
  test ! -d /usr/src/zstd; \
  test ! -d /usr/src/jemalloc; \
  test ! -d /usr/src/python; \
  test ! -d /usr/src/py-spy'

# Fail-closed: dump must print a Python frame when ptrace works. Version-detect
# fails the bake. Other dump failures (podman/buildah RUN seccomp) skip with
# PYSPY_BUILD_PTRACE_UNAVAILABLE. Pin proof is sha256sum of the cargo tarball —
# do not grep -aF libpython3.14t on the stripped binary (hpcperfstats01 2026-09-14
# STEP 27 exit 1 with no dump output). Never pass --gil on FT.
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  test -x /opt/python3.14/bin/py-spy; \
  dump_smoke() { \
    local label="$1" interp="$2" pid out; \
    "$interp" -c "import time; time.sleep(60)" & \
    pid=$!; \
    sleep 1; \
    out=$(timeout 30 /opt/python3.14/bin/py-spy dump --pid "$pid" 2>&1) || true; \
    kill "$pid" 2>/dev/null || true; \
    wait "$pid" 2>/dev/null || true; \
    if echo "$out" | grep -Fq "Failed to find python version"; then echo "$label version-detect"; echo "$out"; false; fi; \
    if echo "$out" | grep -Eq "time.sleep|<module>"; then return 0; fi; \
    echo "PYSPY_BUILD_PTRACE_UNAVAILABLE $label"; \
    echo "$out"; \
    return 0; \
  }; \
  dump_smoke GIL python3; \
  dump_smoke FT /opt/python3.14t/bin/python; \
  /opt/python3.14/bin/py-spy --version'

# Codon FT parse pyext (build stage). Download pinned Codon, compile class-free
# feed_collapse --lib + Py_MOD_GIL_USED trampoline with --mcpu=native / ThinLTO,
# bundle the Codon runtime once in /opt/hpcperfstats/codon_runtime, which both
# kernels link through $ORIGIN/../codon_runtime (one runtime and one Boehm GC
# per process). Runtime copies only /opt/hpcperfstats/codon_{parse,metrics,runtime}
# (no /opt/codon in the slim image).
FROM python-build AS codon-build
ENV CODON_VERSION=0.20.8 \
    CODON_TARBALL_SHA256=523e59e9cd9dc55c08eccf478214968aa1c71f93455ae502c2658c08040e7672
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  apt-get update -y; \
  apt-get install -y --no-install-recommends patchelf; \
  apt-get clean; \
  rm -rf /var/lib/apt/lists/*; \
  curl -fsSL "https://github.com/exaloop/codon/releases/download/v${CODON_VERSION}/codon-linux-x86_64.tar.gz" \
    -o /tmp/codon.tar.gz; \
  echo "${CODON_TARBALL_SHA256}  /tmp/codon.tar.gz" | sha256sum -c -; \
  mkdir -p /opt/codon; \
  tar -xzf /tmp/codon.tar.gz -C /opt/codon --strip-components=1; \
  rm -f /tmp/codon.tar.gz; \
  test -x /opt/codon/bin/codon; \
  /opt/codon/bin/codon --version | grep -F "${CODON_VERSION}"'
COPY hpcperfstats/dbload/codon/ /tmp/codon-src/
RUN chmod +x /tmp/codon-src/build_codon_ext.sh \
  && CODON_HOME=/opt/codon CODON_SRC=/tmp/codon-src \
     CODON_OUT=/opt/hpcperfstats/codon_parse \
     /tmp/codon-src/build_codon_ext.sh \
  && test -f /opt/hpcperfstats/codon_parse/hpcperfstats_codon_parse.so \
  && test -f /opt/hpcperfstats/codon_parse/libhpcperfstats_codon_kernel.so \
  && test -f /opt/hpcperfstats/codon_runtime/libcodonrt.so \
  && test -f /opt/hpcperfstats/codon_runtime/libomp.so \
  && test -f /opt/hpcperfstats/codon_runtime/libgfortran.so.5 \
  && test -f /opt/hpcperfstats/codon_runtime/libquadmath.so.0 \
  && test -f /opt/hpcperfstats/codon_runtime/libgcc_s.so.1 \
  && test ! -e /opt/hpcperfstats/codon_parse/libcodonrt.so \
  && rm -rf /tmp/codon-src
# update_metrics columnar kernels (COPY decode + segment reductions): same
# bake shape, own pyext dir, same shared codon_runtime. Fail closed: the scheduler refuses to start
# without hpcperfstats_codon_metrics.so on /opt/python3.14t.
COPY hpcperfstats/analysis/metrics/codon/ /tmp/codon-metrics-src/
RUN chmod +x /tmp/codon-metrics-src/build_codon_metrics_ext.sh \
  && CODON_HOME=/opt/codon CODON_SRC=/tmp/codon-metrics-src \
     CODON_OUT=/opt/hpcperfstats/codon_metrics \
     /tmp/codon-metrics-src/build_codon_metrics_ext.sh \
  && test -f /opt/hpcperfstats/codon_metrics/hpcperfstats_codon_metrics.so \
  && test -f /opt/hpcperfstats/codon_metrics/libhpcperfstats_codon_metrics_kernel.so \
  && test ! -e /opt/hpcperfstats/codon_metrics/libcodonrt.so \
  && test ! -e /opt/hpcperfstats/codon_metrics/libomp.so \
  && rm -rf /tmp/codon-metrics-src /opt/codon

# Slim runtime: COPY only /opt install prefixes (never /usr/src or cmake build dirs).
FROM debian:trixie-20261123-slim AS hpcperfstats-base

RUN /bin/bash -o pipefail -c "useradd -u 901860 -ms /bin/bash hpcperfstats \
    && mkdir -p /hpcperfstats /home/hpcperfstats/.ssh \
        /var/lib/hpcperfstats-syslog \
    && chmod 700 /home/hpcperfstats/.ssh \
    && chown hpcperfstats:hpcperfstats /home/hpcperfstats/.ssh"

# Runtime apt only (no compilers / *-dev).
RUN /bin/bash -o pipefail -c "apt-get update -y \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
       supervisor rsync syslog-ng util-linux time \
       net-tools procps gdb strace netcat-openbsd \
       vim nano lsof openssh-client fd-find\
       curl ca-certificates libreadline8t64 \
       libssl3t64 libsqlite3-0 libbz2-1.0 liblzma5 \
       libncursesw6 libuuid1 libgdbm6t64 libgdbm-compat4t64 \
       libexpat1 libpq5 libmariadb3 libunwind8 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*"

COPY --from=python-build /opt/jemalloc /opt/jemalloc
COPY --from=python-build /opt/zlib-ng /opt/zlib-ng
COPY --from=python-build /opt/zstd /opt/zstd
COPY --from=python-build /opt/mpdecimal /opt/mpdecimal
COPY --from=python-build /opt/libffi /opt/libffi
COPY --from=python-build /opt/python3.14 /opt/python3.14
COPY --from=python-build /opt/python3.14t /opt/python3.14t
# Bust when codon-build output changes but Buildah reuses a stale COPY --from layer.
ARG HPCPERFSTATS_CODON_CACHEBUST=0
COPY --from=codon-build /opt/hpcperfstats/codon_parse /opt/hpcperfstats/codon_parse
COPY --from=codon-build /opt/hpcperfstats/codon_metrics /opt/hpcperfstats/codon_metrics
COPY --from=codon-build /opt/hpcperfstats/codon_runtime /opt/hpcperfstats/codon_runtime

# Default syslog-ng allowlist fragment; a manual
# `python3 -m hpcperfstats.render_syslog_ng_generated` overwrites it.
RUN /bin/bash -o pipefail -c "printf '%s\n' \
    '# Generated fallback (build-time default). render_syslog_ng_generated rewrites this file.' \
    'source s_net {' \
    '       tcp(ip(0.0.0.0) port(514) max-connections (100) log_iw_size(100000)) ;' \
    '       udp(ip(0.0.0.0) port(514));' \
    '};' \
    '' \
    'filter f_hps_syslog_allow_net {' \
    '       netmask(0.0.0.0/0);' \
    '};' \
    > /var/lib/hpcperfstats-syslog/generated.conf \
    && chmod 644 /var/lib/hpcperfstats-syslog/generated.conf"

# Recreate GIL /usr/local symlinks, ldconfig paths, jemalloc preload (path A + B).
# Podman/buildah wraps RUN in sh -c "..."; any " inside a -c '...' script terminates
# that outer quote (Unterminated quoted string). Keep this script free of ".
# Do not call `file` here: debian:trixie-slim does not install it (python-build does).
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  mkdir -p /usr/local/bin /usr/local/lib; \
  ln -sfn /opt/python3.14/bin/python3 /usr/local/bin/python3; \
  ln -sfn /opt/python3.14/bin/python3.14 /usr/local/bin/python3.14; \
  ln -sfn /opt/python3.14/bin/pip3 /usr/local/bin/pip3; \
  ln -sfn /opt/python3.14/bin/pip3.14 /usr/local/bin/pip3.14; \
  if [ -e /opt/python3.14/bin/gunicorn ]; then ln -sfn /opt/python3.14/bin/gunicorn /usr/local/bin/gunicorn; fi; \
  for so in /opt/python3.14/lib/libpython3.14.so*; do ln -sfn $so /usr/local/lib/${so##*/}; done; \
  for b in zstd zstdcat zstdgrep zstdless zstdmt unzstd; do \
    if [ -e /opt/zstd/bin/$b ]; then \
      ln -sfn /opt/zstd/bin/$b /usr/local/bin/$b; \
      ln -sfn /opt/zstd/bin/$b /usr/bin/$b; \
    fi; \
  done; \
  echo /opt/jemalloc/lib > /etc/ld.so.conf.d/jemalloc.conf; \
  echo /opt/zlib-ng/lib > /etc/ld.so.conf.d/zlib-ng.conf; \
  echo /opt/zstd/lib > /etc/ld.so.conf.d/zstd.conf; \
  echo /opt/mpdecimal/lib > /etc/ld.so.conf.d/mpdecimal.conf; \
  if [ -d /opt/libffi/lib/x86_64-linux-gnu ]; then \
    echo /opt/libffi/lib/x86_64-linux-gnu > /etc/ld.so.conf.d/libffi.conf; \
  else \
    echo /opt/libffi/lib > /etc/ld.so.conf.d/libffi.conf; \
  fi; \
  echo /opt/python3.14/lib > /etc/ld.so.conf.d/python314.conf; \
  echo /opt/python3.14t/lib > /etc/ld.so.conf.d/python314t.conf; \
  echo /opt/python3.14/lib > /etc/ld.so.conf.d/mkl-gil.conf; \
  echo /opt/python3.14t/lib > /etc/ld.so.conf.d/mkl-ft.conf; \
  ldconfig; \
  JE_SO=/opt/jemalloc/lib/libjemalloc.so.2; \
  test -f $JE_SO; \
  echo $JE_SO > /etc/ld.so.preload; \
  test -s /etc/ld.so.preload; \
  test -x /usr/local/bin/zstd; \
  _zstd_usr=$(readlink -f /usr/local/bin/zstd); \
  _zstd_opt=$(readlink -f /opt/zstd/bin/zstd); \
  test $_zstd_usr = $_zstd_opt; \
  /usr/local/bin/zstd --version | grep -F 1.6.0 \
'

# Codon pyext lands via COPY --from=codon-build (above). Own for pipeline uid.
RUN test -f /opt/hpcperfstats/codon_parse/hpcperfstats_codon_parse.so \
  && test -f /opt/hpcperfstats/codon_metrics/hpcperfstats_codon_metrics.so \
  && test -f /opt/hpcperfstats/codon_runtime/libcodonrt.so \
  && chown -R hpcperfstats:hpcperfstats /opt/hpcperfstats/codon_parse \
    /opt/hpcperfstats/codon_metrics /opt/hpcperfstats/codon_runtime

# psycopg-c (python-build step 8) must load against runtime libpq5 on both ABIs.
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  /usr/local/bin/python3 -W error::RuntimeWarning -c "import psycopg; assert psycopg.pq.__impl__ == \"c\", psycopg.pq.__impl__; assert psycopg.pq.version() > 0"; \
  /opt/python3.14t/bin/python3.14t -W error::RuntimeWarning -c "import sys, psycopg; assert psycopg.pq.__impl__ == \"c\", psycopg.pq.__impl__; assert psycopg.pq.version() > 0; assert sys._is_gil_enabled() is False"'


# Gunicorn stays GIL (/usr/local/bin/gunicorn). background_thread:false is fork-safe for prefork.
# Path B: LD_PRELOAD + ld.so.preload so manylinux wheels hit jemalloc (link-only is not enough).
# Sequential MKL never loads Intel libiomp5, so Codon's LLVM libomp stays the only
# OpenMP runtime in a process (two runtimes abort it with OMP Error #15).
ENV LD_PRELOAD=/opt/jemalloc/lib/libjemalloc.so.2 \
    MALLOC_CONF=background_thread:false,metadata_thp:auto \
    MKL_THREADING_LAYER=SEQUENTIAL \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_ROOT_USER_ACTION=ignore \
    HPCPERFSTATS_INI=/home/hpcperfstats/hpcperfstats.ini \
    STATIC_ROOT=/home/hpcperfstats/staticfiles \
    PATH=/usr/local/bin:/opt/zstd/bin:/opt/python3.14/bin:/opt/python3.14t/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin

# An MKL BLAS matmul and a numexpr VML evaluate, before and after Codon's libomp
# is deep-bound and initialized as the bridges do it, leave libiomp5 unmapped on
# both ABIs.
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  for py in /usr/local/bin/python3 /opt/python3.14t/bin/python; do \
    for first in mkl omp; do \
      $py -c "import ctypes, os, sys; import numpy as np, numexpr as ne; \
a = np.ones((512, 512)); x = np.arange(1 << 21, dtype=np.float64); \
mkl = lambda: (a @ a)[0, 0] == 512.0 \
and ne.evaluate(\"sin(x) + 1\", local_dict={\"x\": x}).size == x.size; \
omp = lambda: ctypes.CDLL(\"/opt/hpcperfstats/codon_runtime/libomp.so\", \
mode=os.RTLD_NOW | os.RTLD_DEEPBIND | os.RTLD_GLOBAL).omp_get_max_threads() >= 1; \
steps = [mkl, omp] if sys.argv[1] == \"mkl\" else [omp, mkl]; \
assert all([s() for s in steps]), sys.argv[1]; \
maps = open(\"/proc/self/maps\").read(); \
assert \"libmkl_rt\" in maps and \"codon_runtime/libomp.so\" in maps, sys.executable; \
assert \"libiomp5\" not in maps, (sys.executable, sys.argv[1])" $first; \
    done; \
  done'

WORKDIR /home/hpcperfstats

COPY --chown=hpcperfstats:hpcperfstats . .

# .git is in the build context for frontend-builder SPA bake only — do not ship history.
# Before dropping it, write the staff /api/session/ build identity
# (hpcperfstats/site/build_identity.py): the build arg commit, else HEAD read
# from the ref files (no git binary in this stage), plus the UTC build time.
# A commit that is not lowercase hex is written as null.
ARG HPCPERFSTATS_GIT_COMMIT=unknown
RUN /bin/bash -o pipefail -c '\
  set -euo pipefail; \
  cd /home/hpcperfstats; \
  commit="${HPCPERFSTATS_GIT_COMMIT:-unknown}"; \
  if [[ ! "${commit}" =~ ^[0-9a-f]{7,40}$ && -f .git/HEAD ]]; then \
    head="$(cat .git/HEAD)"; \
    commit="${head}"; \
    if [[ "${head}" == "ref: "* ]]; then \
      ref="${head#ref: }"; \
      commit=""; \
      if [[ -f ".git/${ref}" ]]; then \
        commit="$(cat ".git/${ref}")"; \
      elif [[ -f .git/packed-refs ]]; then \
        while read -r sha name; do \
          if [[ "${name}" == "${ref}" ]]; then commit="${sha}"; fi; \
        done < .git/packed-refs; \
      fi; \
    fi; \
  fi; \
  commit_json=null; \
  if [[ "${commit}" =~ ^[0-9a-f]{7,40}$ ]]; then \
    commit_json="\"${commit}\""; \
  fi; \
  built_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; \
  printf "{\"commit\": %s, \"built_at\": \"%s\"}\n" \
    "${commit_json}" "${built_at}" \
    > hpcperfstats/site/build_identity.json; \
  echo "build identity: commit=${commit_json} built_at=${built_at}"; \
  rm -rf /home/hpcperfstats/.git'

# Cloud-synced checkouts may not preserve host execute bits; compose invokes these
# scripts directly as container commands.
# django_startup.sh runs collectstatic + spa_static_root_heal + sidecar
# compress on every web start:
# that fingerprint heal is what lands a new SPA into compose staticfiles_data after
# a from-scratch image rebuild (image collectstatic alone cannot write the volume).
RUN chmod +x \
    /home/hpcperfstats/services-conf/django_startup.sh \
    /home/hpcperfstats/services-conf/supervisor_startup.sh \
    /home/hpcperfstats/services-conf/rsync_data_wrapper.sh \
    /home/hpcperfstats/services-conf/rsync_data.sh \
    /home/hpcperfstats/services-conf/rsync_data.sh.example

# Install the hpcperfstats package (deps already installed in python-build) for both ABIs.
RUN /bin/bash -o pipefail -c "python3 -m pip install --no-cache-dir --no-deps . \
    && /opt/python3.14t/bin/python3.14t -m pip install --no-cache-dir --no-deps . \
    && python3 -m pip cache purge \
    && /opt/python3.14t/bin/python3.14t -m pip cache purge"

# Pipeline-only refresh: scripts/rebuild_pipeline.sh populates
# .build/pipeline-rebuild-frontend/ from the live deployment before build.
# Must appear before hpcperfstats-full: podman-compose often ignores build.target
# and builds the last stage; rebuild_pipeline.sh passes --target explicitly.
FROM hpcperfstats-base AS hpcperfstats-pipeline-refresh

COPY .build/pipeline-rebuild-frontend/ \
    /home/hpcperfstats/hpcperfstats/site/hpcperfstats_site/static/frontend/
RUN chown -R hpcperfstats:hpcperfstats \
    /home/hpcperfstats/hpcperfstats/site/hpcperfstats_site/static/frontend

RUN /bin/bash -o pipefail -c "/usr/local/bin/python3 hpcperfstats/site/manage.py collectstatic --noinput --clear && /usr/local/bin/python3 -m hpcperfstats.site.lib.compress_static_sidecars"

# Default image: npm-built frontend from frontend-builder (last stage = default target).
FROM hpcperfstats-base AS hpcperfstats-full

COPY --from=frontend-builder --chown=hpcperfstats:hpcperfstats \
    /tmp/frontend-static \
    /home/hpcperfstats/hpcperfstats/site/hpcperfstats_site/static/frontend

# Image collectstatic: fail-fast at build and for runs without a compose volume
# over STATIC_ROOT. Compose mounts named volume staticfiles_data at
# /home/hpcperfstats/staticfiles, which masks this image layer — build cannot
# sync the live volume. After recreate, django_startup.sh (above) runs
# collectstatic on the volume, then spa_static_root_heal fingerprint-compares
# package vs volume machine/index.html and replaces STATIC_ROOT/frontend on
# drift, then compress_static_sidecars writes Brotli/Gzip siblings. Optional
# SPA-only hot path: scripts/rebuild_frontend.sh (no full rebuild).
RUN /bin/bash -o pipefail -c "/usr/local/bin/python3 hpcperfstats/site/manage.py collectstatic --noinput --clear && /usr/local/bin/python3 -m hpcperfstats.site.lib.compress_static_sidecars"

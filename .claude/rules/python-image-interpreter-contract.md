---
paths:
  - "/.dockerignore"
  - "hpcperfstats/analysis/metrics/codon/**"
  - "hpcperfstats/analysis/metrics/lib/columnar/**"
  - "hpcperfstats/analysis/metrics/lib/gen/jid_table.py"
  - "hpcperfstats/analysis/metrics/lib/metrics.py"
  - "hpcperfstats/analysis/metrics/lib/plot/**"
  - "hpcperfstats/analysis/metrics/tests/test_bokeh_from_arrays.py"
  - "hpcperfstats/analysis/metrics/tests/test_codon_kernels.py"
  - "hpcperfstats/analysis/metrics/tests/test_columnar_*.py"
  - "hpcperfstats/analysis/metrics/tests/test_columnar_*/**/*.py"
  - "hpcperfstats/dbload/codon/**"
  - "hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py"
  - "hpcperfstats/dbload/lib/sync_timedb_parsing.py"
  - "hpcperfstats/site/frontend/app/bokeh-playwright-smoke/**"
  - "hpcperfstats/site/frontend/next.config.ts"
  - "hpcperfstats/site/frontend/package.json"
  - "hpcperfstats/site/frontend/scripts/copy-next-export.mjs"
  - "hpcperfstats/site/frontend/test/**"
  - "hpcperfstats/site/frontend/tsconfig*.json"
  - "hpcperfstats/site/frontend/tsconfig*/**/*.json"
  - "hpcperfstats/site/lib/machine/job_detail_artifacts.py"
  - "hpcperfstats/site/lib/machine/job_plot_artifacts.py"
  - "hpcperfstats/tests/test_codon_*.py"
  - "hpcperfstats/tests/test_codon_*/**/*.py"
  - "hpcperfstats/tests/test_dockerfile_jemalloc_cpython.py"
  - "hpcperfstats/tests/test_dockerfile_mkl_source_stack.py"
  - "hpcperfstats/tests/test_dockerfile_python_deps_cache.py"
  - "hpcperfstats/tests/test_dockerignore_test_artifacts.py"
  - "hpcperfstats/tests/test_sync_timedb_codon_bridge.py"
  - "scripts/metrics_codon_scaling_report.py"
  - "scripts/metrics_columnar_ab_report.py"
  - "scripts/metrics_golden_corpus.py"
  - "scripts/rebuild_frontend.sh"
  - "services-conf/pipeline_web.Dockerfile"
  - "services-conf/supervisord.conf"
  - "tests/experiments/codon/**"
---
# Python image interpreter contract (GIL web + baked pipeline 3.14t)

Dual ABI - GIL /opt/python3.14 (+ /usr/local) for web; baked /opt/python3.14t for pipeline; jemalloc both ways; no INI ABI switch

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Laws

| Concern | Contract |
| --- | --- |
| Web / gunicorn / django_startup | Always GIL `/usr/local/bin/python3` and `/usr/local/bin/gunicorn` (symlinks to `/opt/python3.14`). Image is built from `debian:trixie` / `debian:trixie-slim`, not Hub `python:*`. Forbidden: gunicorn on 3.14t |
| Pipeline daemons | Always free-threaded `/opt/python3.14t/bin/python` for `listend`, `sync_timedb`, `update_metrics` in `services-conf/supervisord.conf` |
| Helpers | Syslog render and `seal_syslog_daily` stay on GIL `/usr/local/bin/python3` when invoked manually; they are not supervisord programs. `supervisor_startup.sh` stays on GIL `/usr/local/bin/python3` |
| Operator `exec … python3` | PATH `python3` remains GIL; do not treat it as the ingest interpreter |
| Pipeline supervisor uid | `[supervisord] user=hpcperfstats` in `services-conf/supervisord.conf`; the three pipeline daemons run under that non-root supervisor |
| INI / env ABI switch | Forbidden - no `*_interpreter` keys, no resolver, no skip build-arg fallback to GIL for pipeline |
| Missing `/opt/python3.14t` | Build must fail or those three supervisord programs fail to start - no silent GIL fallback |
| Host Clang in `python-build` | `clang-22` / `clang++-22`, `llvm-22`, `lld`, `gfortran` from Debian trixie (not metapackage `clang` -> 19). `CC=clang-22`, `CXX=clang++-22`. Install `llvm-profdata-22` and `update-alternatives` to `/usr/bin/llvm-profdata` - CPython `--enable-optimizations` configure requires it on PATH (upstream mini profile merge). Native bake `-O2 -march=native -mtune=native -flto=thin --ld-path=/usr/lib/llvm-22/bin/ld.lld -g0` (`HPC_CLANG_LD_PATH`) via `services-conf/bake_clang_flags.sh` (no custom Clang host-profile bake). Forbidden: dropping `llvm-profdata` when keeping `--enable-optimizations` |
| Dual CPython bake | Compile matching `Python-3.14.10.tgz` twice in `python-build`: GIL `--prefix=/opt/python3.14 --without-mimalloc` and FT `--prefix=/opt/python3.14t --disable-gil` (FT must keep mimalloc; do not pass `--without-mimalloc` with `--disable-gil`). Shared: `--enable-shared --with-lto --with-system-libmpdec`. CPython always uses upstream `--enable-optimizations` + plain `make`/`altinstall` via `hpcperfstats_cpython_make_install`. Forbidden: Clang instrumented host-profile flags, host profile-root namespaces, live soak, or bake-phase env on image bake. Configure `CFLAGS`/`CXXFLAGS` via `hpcperfstats_configure_cflags` only. Do not pass `--with-system-ffi`. Pin libffi via `LIBFFI_CFLAGS`/`LIBFFI_LIBS` + `PKG_CONFIG_PATH` to `/opt/libffi`. Native libmpdec / libffi / zlib-ng (ZLIB_COMPAT) / zstd under `/opt/mpdecimal`, `/opt/libffi`, `/opt/zlib-ng`, `/opt/zstd`. Symlink GIL into `/usr/local` |
| zlib-ng (direct link) | Pin zlib-ng under `/opt/zlib-ng` with `ZLIB_COMPAT=ON` (ThinLTO bake flags). Link both CPythons and source-built numpy/numexpr/pandas with `-I/opt/zlib-ng/include`, `-L/opt/zlib-ng/lib`, `-Wl,-rpath,/opt/zlib-ng/lib`. Fail-closed: `ldd` on `zlib*.so` (not `bin/python*`) resolves `/opt/zlib-ng/…libz`, plus `import zlib` version contains `zlib-ng`. Same pattern for `_decimal*.so`->libmpdec and `_ctypes*.so`->libffi. Do not explicitly apt-install `zlib1g` / `zlib1g-dev` (transitive Depends from other packages are OK). Do not `LD_PRELOAD` libz (jemalloc preload stays). Runtime `COPY` only `/opt/zlib-ng` (and sibling `/opt/*` install prefixes) - never `/usr/src` or cmake `build/` trees; builder must `rm -rf` those and fail-closed if `/usr/src` leftovers remain |
| zstd (lib + CLI) | Pin zstd 1.6.0 under `/opt/zstd` (ThinLTO `MOREFLAGS`). Build with `HAVE_ZLIB=1` and `CPPFLAGS`/`LDFLAGS`/`PKG_CONFIG_PATH` pointing at `/opt/zlib-ng` so the CLI's gzip (`.gz`) support links zlib-ng (fail-closed `ldd /opt/zstd/bin/zstd` -> `/opt/zlib-ng/…libz`). Link both CPythons with pkg-config / `-I/opt/zstd/include`, `-L/opt/zstd/lib`, `-Wl,-rpath,/opt/zstd/lib`. Fail-closed: `ldd` on `_zstd*.so` resolves `/opt/zstd/…libzstd`; `import _zstd` / `compression.zstd` with `_zstd.zstd_version` starting `1.6.`. Runtime `COPY /opt/zstd`, `ld.so.conf.d`, symlink `zstd`/`unzstd`/... into `/usr/local/bin` and `/usr/bin`, `PATH` includes `/opt/zstd/bin`. Do not apt-install `zstd` (our CLI replaces the system binary). Do not `LD_PRELOAD` libzstd |
| Jemalloc both ways | Pin jemalloc under `/opt/jemalloc`. Force-link both ABIs with `-Wl,--no-as-needed -ljemalloc` (and source-built numpy/numexpr/pandas). Runtime `ENV LD_PRELOAD` jemalloc soname and `/etc/ld.so.preload` so manylinux wheels also interpose (link-only is not enough). Image default `MALLOC_CONF=background_thread:false,metadata_thp:auto` for GIL gunicorn prefork. Supervisord 3.14t programs may set `background_thread:true,…` without unsetting `LD_PRELOAD` or emptying `ld.so.preload`. Forbidden: `patchelf --add-needed` sweep of site-packages; `--disable-initial-exec-tls` on jemalloc |
| One OpenMP runtime per process | Runtime `ENV MKL_THREADING_LAYER=SEQUENTIAL` in `hpcperfstats-base` so MKL (`mkl_rt`) never loads Intel `libiomp5`; Codon's LLVM `libomp` (`/opt/hpcperfstats/codon_runtime/libomp.so`, deep-bound by the Codon bridges) is the only OpenMP runtime in any web or pipeline process (two runtimes abort with `OMP: Error #15`, hpcperfstats02 2026-12-16). The runtime-stage gate runs an MKL BLAS matmul and a numexpr VML evaluate around a deep-bound, initialized `libomp` on both ABIs in both orders and fails if `libiomp5` is mapped. The Codon metrics bridge never loads `libomp` under a GIL interpreter (`reason=gil_interpreter`). Forbidden: removing the ENV, or setting `MKL_THREADING_LAYER=INTEL`/`GNU`. Regression: `test_runtime_mkl_is_sequential_so_one_openmp_runtime_per_process` |
| Dual pip | Install runtime deps into both `/opt/python3.14` (cp314, via `/usr/local`) and `/opt/python3.14t` (cp314t) in `python-build`; runtime only `pip install --no-deps .`. no `/opt/hpcperfstats-ft` second tree. Image uses pip `image-build` MKL then source-builds numpy (MKL BLAS/LAPACK + `-Dcpu-baseline=native` / `-Dcpu-dispatch=max`), numexpr (Intel VML via `site.cfg` + `--no-deps`), and pandas with `--no-binary` + `--no-deps` and `-march=native` (scipy not in the scientific stack). `--no-deps` is mandatory on both numexpr and pandas so pip cannot replace MKL numpy with a manylinux OpenBLAS wheel; re-assert `numpy.show_config(mode="dicts")` still mentions MKL after each. numexpr `pip download --no-binary=:all:` must also pass `--no-build-isolation` (with image-build + already-built MKL numpy): otherwise pip still installs isolated PEP517 build deps and rebuilds numpy/meson-python/patchelf (fails without `aclocal`). `python-dateutil` (pandas runtime dep; pulls `six`) is a `project.dependencies` pin installed in the rest wheel layer; `import pandas` smoke runs after that rest install. Rest RUNs stay wheel-only (no `--no-binary`). After each rest layer, `--force-reinstall --no-binary brotli` with `CFLAGS`/`CXXFLAGS` `-O3 -march=native -mtune=native -flto -g0` plus a round-trip `import brotli` smoke; host `.venv` keeps the PyPI `brotli` wheel. `image-build` includes `versioneer[toml]` so pandas meson `generate_version.py` works under `--no-build-isolation`. After all pip layers (image-build + MKL source + rest + native brotli + pyinstrument), uninstall build-only / devel packages from the image-build install set: `meson`/`meson-python`/`ninja`/`versioneer`/`pyproject-metadata`/`mkl-devel`/`mkl-include`/`tbb-devel`. Keep `cython`, `mkl` + OpenMP/TBB/UR runtime (`intel-openmp`, `intel-cmplr-lib-ur`, `tcmlib`, `umf`, `tbb`, `onemkl-license`), and `packaging`/`setuptools`/`wheel` (`packaging` is required by Bokeh; rest Django/DRF/... deps do not need the pruned set). `python-build` ENV `PATH` must include `/opt/python3.14/bin` and `/opt/python3.14t/bin` before MKL source builds so Meson finds `cython`/`meson`/`ninja` console scripts (symlinking only `python3`/`pip3` into `/usr/local/bin` is not enough). Per-ABI RUNs must put that ABI's prefix `bin/` first on `PATH` and fail-closed `test "$(command -v cython)" = "/opt/python3.14…/bin/cython"` so GIL Meson does not pick FT cython (or the reverse). GIL pip RUNs use `python3 -m pip` (not bare `pip`). Build images on the prod host that runs them - `native` is not portable across CPU generations. Host `.venv` keeps PyPI wheels - never install `.[image-build]` on macOS ARM |
| Native extensions on 3.14t | Any new native-extension dependency loaded by pipeline code must be checked on `/opt/python3.14t` with `-W error::RuntimeWarning` and `sys._is_gil_enabled() is False` after import and use. A module built `gil_used = true` (or with no `cp314t` wheel) re-enables the GIL process-wide. Rejected counter-example: django-vcache 3.2.0 (Rust driver declares `gil_used = true`, no cp314t wheel). The cache stack is pure-Python valkey-py + django-valkey; the `libvalkey` C parser extra is intentionally not used |
| psycopg implementation | python-build step 8 compiles `psycopg-c` (pin taken from the `pyproject.toml` `psycopg==` line, never a second literal) for both ABIs with `libpq-dev` in the build stage only; the build and the `hpcperfstats-base` runtime check fail unless `psycopg.pq.__impl__ == "c"` on both, `-W error::RuntimeWarning`, and `sys._is_gil_enabled() is False` on 3.14t. Runtime keeps `libpq5`. Daemon boot `python_abi ... psycopg_impl=` feeds `METRICS-T0-PSYCOPG-IMPL` / `LISTEND-T0-PSYCOPG-IMPL` (fail on a 3.14t `python`/`absent`). Host `.venv` keeps `psycopg[binary]` from the `test` extra. Regression: `test_dockerfile_psycopg_c.py` |
| Host `.venv` | GIL 3.14 only (Homebrew `python@3.14`); host 3.14t not required for pytest |

## Follow-on (not this interpreter change)

listend, sync_timedb, and update_metrics workers use in-process threads sharing ordinary Python objects (no `/dev/shm` payload bus and no Valkey payload bus). Do not:

- Restore listend spawn Processes or POSIX SharedMemory
- Restore update_metrics process pools for metrics compute, SIGALRM per-job timers, or process-worker fallbacks. Exception (2026-10-31): the Bokeh prewarm runs in forkserver worker processes owned by `hpcperfstats/analysis/metrics/lib/prewarm_process_pool.py` (`[PIPELINE] metrics_prewarm_processes`, `auto` = one per metrics thread) because Bokeh model construction serialises on free-threaded interpreter locks (`sys.modules` dict, `_abc` cache sets) and the stop-the-world GC: 16 threads 7.3 jobs/min vs 28 processes 40.4 on hpcperfstats-dev. The parent thread ships the decoded `ColumnarJobTable` to the child; metrics compute, COPY reads and persistence stay on threads
- Use Valkey as a worker-data bus for daemon-private queues
- Remove the in-process job store / disk sidecar (`.sync_timedb_job_store.json`) without a replacement durability path
- Put gunicorn on 3.14t

## Validation

- Unit: `test_dockerfile_python_deps_cache.py`, `test_dockerfile_mkl_source_stack.py`, `test_dockerfile_jemalloc_cpython.py`, `test_dockerfile_pyspy.py`, `test_pyproject_image_build_extra.py`, `test_supervisord_pipeline_python.py`, `test_hpcperfstats_ini_example.py` (no interpreter keys), `test_python_abi_startup_log.py`, `test_dockerfile_psycopg_c.py`, `test_dockerfile_mkl_source_stack.py::test_runtime_mkl_is_sequential_so_one_openmp_runtime_per_process`
- Compose smoke: web `python3` is 3.14.8 GIL; live pipeline argv is `/opt/python3.14t/...` and logs `python_abi … Py_GIL_DISABLED=1`; `/proc/self/maps` and `LD_PRELOAD`/`ld.so.preload` show jemalloc on both ABIs; after image rebuild, GIL and 3.14t `numpy.show_config(mode="dicts")` mention MKL and `numexpr.use_vml` is true
- py-spy: PATH `py-spy` is a python-build cargo binary (SHA-pinned 0.4.2 + PR #860 until official >0.4.2 advertises `libpython3.14t`), installed into `/opt/python3.14/bin`. Pin proof is `sha256sum -c` on the cargo tarball - do not `grep -aF libpython3.14t` the stripped binary (that string is not a contiguous fail-closed check). Bake must still fail on `Failed to find python version`. Dump frames are required when ptrace works; other dump failures during podman/buildah `RUN` skip as `PYSPY_BUILD_PTRACE_UNAVAILABLE` (build seccomp, not version-detect) - prove attach with container-root `py-spy dump` after `up`. Forbidden: unpinned `pip install py-spy`; rustc/cargo on `hpcperfstats-base`; `--gil` against free-threaded targets

## Overlap

- `.claude/rules/immutable-image-ini-policy.md` - ABI is baked in the image, not an operator INI knob
- `.claude/rules/workspace-layout-and-python-env.md` - host venv vs image interpreters
- `.claude/rules/process-title-and-pool-labels.md` - titles still apply under 3.14t argv
- `.claude/rules/sync-timedb-change-regression-gate.md` - run battery after interpreter bumps that affect spawn/fork workers

---
paths:
  - "monitor/**"
  - "monitor/**/Makefile.am"
  - "monitor/**/configure.ac"
  - "monitor/**/hpcperfstats.spec"
  - "monitor/Makefile.am"
  - "monitor/configure.ac"
  - "monitor/hpcperfstats.spec"
  - "monitor/scripts/**"
  - "monitor/scripts/build_static_bundle.sh"
  - "monitor/scripts/cross_compile_test.sh"
  - "monitor/src/Makefile.am"
---
# Monitor verification (canonical)

Canonical verification for monitor C/build — static bundle script, not ad-hoc make

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

For **HPCPerfStats/monitor** code, dependency wiring, Autotools changes, or **`hpcperfstats.spec`** / packaging edits, **do not** treat simpler checks as sufficient verification:

- Do **not** rely on ad-hoc `configure && make` or `make check` alone when the build tree is using **system** `librabbitmq` / `libev` without the **pinned static prefix** produced by the bundle scripts. No arch builds or links a PMU library since 3.1 Phases 2+3: x86 (`--with-cpu-counter-backend=x86`) and aarch64 (`arm`) counters are direct perf, and the bundle pins only libev, rabbitmq-c and (for the eBPF profiler) libbpf. No arch needs `libdcgm` / `libnvidia-ml` at build time (runtime `dlopen`).
- Do **not** skip the static path because it is slower; it is the **source-of-truth** link and configure path for this project.
- When **`HPCPerfStats/monitor/hpcperfstats.spec`** changes, do **not** skip **spec verification** below; the spec **`%build`** invokes the same static bundle path and must stay consistent with **`configure.ac`** (**monitor-version-and-packaging**).

## Canonical verifier

Run **`HPCPerfStats/monitor/scripts/build_static_bundle.sh`** (from `HPCPerfStats/monitor/` as cwd, or pass the script path explicitly). It:

1. Builds and installs **pinned** static archives into `PREFIX` (default: repo `.build/prefix-static`) unless `SKIP_DEPS=1`.
2. Configures the monitor with **`--enable-all-static`**, **`--with-cpu-counter-backend=auto`**, and host probes that add **`--disable-infiniband`**, **`--disable-gpu`**, or **`--disable-amd-gpu`** when matching devel stacks are missing (see script header).
3. Runs **`make`** in `HPCPerfStats/monitor/.build-static` and prints **`ldd`** hints for `hpcperfstatsd`.

**Environment**: `PREFIX`, `SRCDIR`, `SKIP_DEPS`, `JOBS`; see script header. Use **`SKIP_DEPS=1`** when `PREFIX` already contains the static `.a` files and you only changed monitor sources.

**Deps-only** (populate prefix without building the daemon): **`HPCPerfStats/monitor/scripts/ensure_dotbuild_prefix_static.sh`** or **`./scripts/build_static_bundle.sh --deps-only`**.

**Dependency tarballs**: Default **`rabbitmq-c`** URL uses **`alanxz/rabbitmq-c`** on GitHub (the **`rabbitmq/rabbitmq-c`** archive path 404s). After each download, **`fetch_url`** runs **`gzip -t`** on **`.tar.gz`** / **`.tgz`** targets so tiny HTML error bodies fail fast; override with **`RABBITMQ_C_URL_FMT`** if you mirror tarballs.

## Tests after the script

The bundle script runs **`make`** but does **not** run **`make check`**. After a successful script run, run **`make check`** in **`HPCPerfStats/monitor/.build-static`** (build tree root, not `src/`) so the **`tests/`** suite runs, or run **`HPCPerfStats/monitor/tests/run_tests.sh`** with the same build directory.

After **`make check`** (and any other compile/test steps in **`.build-static`**) **succeed**, run **`make distclean`** in **`HPCPerfStats/monitor/.build-static`** before finishing—see **monitor-post-verify-distclean** (in-source **`monitor/`** builds and **`make dist`** flows included there).

## RPM spec (`hpcperfstats.spec`)

When **`hpcperfstats.spec`** or **RPM-related** fields (**`Version:`**, **`Release:`**, **`%build`**, **`%install`**, **`BuildRequires`**, **`%changelog`**) change, extend verification beyond the direct **`build_static_bundle.sh`** run (the spec’s **`%build`** already calls that script for real RPM builds).

**Required (parse / query):** requires **`rpmspec`** from the **`rpm-build`** (or equivalent) package:

```bash
cd HPCPerfStats/monitor
rpmspec -P hpcperfstats.spec >/dev/null
```

Optional sanity on **`Name` / `Version` / `Release`** (main package line is first when the host does not synthesize extra query rows):

```bash
rpmspec -q --queryformat '%{name}-%{version}-%{release}\n' hpcperfstats.spec | head -1
```

**Full RPM build (optional, CI or before release):** confirms **`%prep` / `%build` / `%install`** end-to-end. From **`HPCPerfStats/monitor/`**:

```bash
./scripts/prepare_rpmbuild_dirs.sh
# then run the rpmbuild -ba line the script prints
```

Prepare removes prior **`./embedded-static-prefix/`** and **`./rpmbuild/`**, recreates **`rpmbuild/`**, runs **`monitor_tree_clean_pre_dist`** (see **monitor-build-clean-workspace**) so each dist build starts from a clean monitor tree, runs **`build_static_bundle.sh --deps-only`** into **`./embedded-static-prefix/`**, runs **`build_static_bundle.sh --print-configure-flags`** and passes those probe-derived flags (e.g. **`--disable-amd-gpu`** when GPUPerfAPI headers are absent) to **`./configure`**, then **`HPC_BUNDLE_EMBED_PREFIX=1 make dist`** so the tarball includes **`embedded-static-prefix/`**, verifies collector **`host_*.h`** headers are in the tarball, copies **`hpcperfstats-<version>.tar.gz`** to **`rpmbuild/SOURCES/`**, and runs **`monitor_tree_clean_post_dist`**. Prepare preflights **`EXTRA_DIST`** paths that are easy to omit from git (e.g. **`tests/scripts/bootstrap_local_rabbitmq.sh`**, **`scripts/lib/*.py`**, **`scripts/lib/monitor_tree_clean.sh`**). Dependency downloads happen only in this prepare step (needs **network** unless **`SKIP_DEPS=1`** and **`PREFIX`** is pre-filled).

**Dist tarball contract:** Collector headers **`host_cpu.h`**, **`host_mem.h`**, **`host_net.h`**, **`host_ps.h`** must appear in **`hpcperfstatsd_SOURCES`** in **`src/Makefile.am`** or **`make dist`** / **`rpmbuild`** will omit them (RPM **`%build`** unpacks the tarball, not the git tree). **`host_key_alias.h`** is the established pattern.

The spec **`%build`** sets **`PREFIX`** to **`embedded-static-prefix`** inside the unpacked sources, **`SKIP_DEPS=1`**, and runs **`./scripts/build_static_bundle.sh`**, which **does not** rebuild third-party static libs—only configures and compiles **hpcperfstatsd**. **`rpmbuild`** does not need **curl/cmake** for vendored deps. Install the spec’s **`BuildRequires`** before **`rpmbuild`**.

**Debug RPM (`hpc_debug_build 1`):** spec sets **`HPC_BUNDLE_ENABLE_DEBUG=1`** so configure gets **`--enable-debug`** (DEBUG **`/dev/shm`** mirror when the daemon runs). **`-g3` alone is insufficient** — see **monitor-debug-vs-symbols**. Release RPM (no macro) uses **`HPC_BUNDLE_RELEASE_BUILD=1`** and **`--disable-debug`**. Prepare prints **only** the **`rpmbuild`** for the requested mode (release by default; debug + verify notes with **`--debug-build`**). The same tarball serves either path.

If **`rpmlint`** is installed, run **`rpmlint hpcperfstats.spec`** on spec edits.

## Summary for handoffs

When reporting verification, state that **`build_static_bundle.sh` completed** (and **`make check`** in `.build-static` if tests were run), and that **`make distclean`** ran in the build directory after success (**monitor-post-verify-distclean**). Mention `SKIP_DEPS=1` / `PREFIX` when relevant. If **`hpcperfstats.spec`** was touched, state that **`rpmspec -P`** (and **`rpmbuild -ba`**, if a full RPM build was run) **succeeded**.

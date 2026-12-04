---
paths:
  - "monitor/**"
  - "monitor/**/Makefile.am"
  - "monitor/**/configure.ac"
  - "monitor/Makefile.am"
  - "monitor/configure.ac"
  - "monitor/scripts/**"
  - "monitor/scripts/build_static_bundle.sh"
  - "monitor/scripts/cross_compile_test.sh"
  - "monitor/src/Makefile.am"
---
# Monitor dual verification (static bundle + arch-scoped cross)

After monitor changes, require static bundle + make check; foreign cross only for portable/multi-arch diffs

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

After **any substantive change** under **`HPCPerfStats/monitor/`** (C sources, **`configure.ac`**, **`Makefile.am`**, **`tests/`**, **`scripts/build_static_bundle.sh`**, **`scripts/cross_compile_test.sh`**, packaging/spec tied to the monitor build—**not** typo-only comments with zero behavioral impact), do **not** treat the task as complete until the **native static path for every CPU family that compiles the changed code** succeeds. Foreign **`cross_compile_test.sh`** is **not** automatic for every C change.

## 1. Canonical static bundle + unit tests (on relevant arches)

Follow **`monitor-static-build-verification`** on each required CPU family (see §3):

- Run **`HPCPerfStats/monitor/scripts/build_static_bundle.sh`** (from **`HPCPerfStats/monitor/`**, with **`SKIP_DEPS=1`** / **`PREFIX`** only when that rule allows) when the host **is** that family.
- When the host is **not** that family, use **`cross_compile_test.sh`** with **`TARGETS`** set to that triplet (that is a **needed-arch** compile, not a “run ARM because dual-verify always wants foreign”).
- Run **`make check`** in **`HPCPerfStats/monitor/.build-static`** (native) or the cross script’s **`make check`**.
- Run **`make distclean`** after success per **`monitor-post-verify-distclean`**.

## 2. Foreign cross-compile smoke (`cross_compile_test.sh`)

Run a **foreign** triplet (`--force-foreign --fail-fast`, CPU family differs from the host) **only** when §3 classifies the diff as **portable or multi-arch**.

When foreign smoke **is** required:

- Prefer **`--force-foreign --fail-fast`**.
- Set **`TARGETS`** to a triplet **foreign to this host** that still **compiles the changed code** (do not pick ARM “because it is foreign” for x86-only direct perf diffs).
- Use **`--skip-deps`** only when per-target prefix/sysroots are already populated and the change does not require rebuilding foreign deps.
- If **`configure.ac`** / **`configure`** changed, allow **`autoreconf`** (script default).

## 3. Architecture scope (classify the entire diff)

x86 never uses the `arm` **CPU** backend. DCGM/NVML **GPU** is multi-architecture (runtime `dlopen` on every arch). Since 3.1 Phases 2+3 no arch links a PMU library (`--with-cpu-counter-backend={auto|x86|arm}`, vendor read at runtime): x86 reads core / uncore / RAPL counters by direct perf (`x86_core_perf` / `x86_uncore_perf` / `x86_rapl`; **monitor-x86-direct-perf**), aarch64 reads Grace counters by direct perf (`arm_core_perf` / `arm_imc_scf`; **monitor-arm-direct-perf**). `perf_util.c` is shared by both and portable; the reader unit tests use the fake perf layer and build everywhere.

| Entire diff is only… | Verify on | Skip |
|----------------------|-----------|------|
| **Portable / shared** — daemon core, emit/schema, RabbitMQ, generic collectors, Autotools/scripts that affect all targets | Host native static + **at least one foreign** family | — |
| **DCGM GPU** — `nvidia_gpu*`, `dcgm_gpu_*`, GPU field groups/watch (x86 `dlopen` **and** aarch64 link) | Same as portable (native + foreign) | Do **not** treat GPU as x86-only |
| **x86 CPU backend** — `x86_core_perf*`, `cpu_counter_metrics_x86_publish*`, `x86_uncore_perf*` + Intel IMC / AMD DF collectors, `x86_rapl*` + RAPL collectors, x86 CPUID maps | **x86_64 only** (native on x86; else `TARGETS=x86_64-linux-gnu`) | **aarch64** — the daemon does not build these there |
| **`arm` CPU backend** — Grace/`MONITOR_CPU_BACKEND_ARM` util/clock and direct perf (`arm_core_perf`, `arm_imc*`, `cpu_counter_metrics_arm_*`; not GPU, not `host_power_socket`) | **aarch64 only** (native on ARM; else `TARGETS=aarch64-linux-gnu`; the foreign sysroot builds it, no libdcgm needed) | **x86_64** — not an x86 CPU backend (portable `perf_util` tests still run there) |
| **Bundle / configure / prepare** that changes which families build the `x86` or `arm` backend, and **shared `perf_util*`** | **x86_64 and aarch64** | — |
| **Mixed families** (x86 backend + GPU, `arm` CPU + portable such as `host_power_socket`, …) | **Union** of the rows above | Skip only families none of the slices use |

**Shared DCGM session** (`dcgm_session.c` and similar) is **not** CPU-only if GPU still compiles it — use the DCGM GPU / portable row.

Handoffs must state native bundle result, **`TARGETS`** that ran, **`--force-foreign`** when used, and **which CPU families were skipped and why** (cite this table). Do not claim dual-verify complete after skipping a family the table still requires.

## Relation to other rules

- This **adds** arch-scoped cross alongside the static bundle; it does **not** replace **`monitor-static-build-verification`** or **`monitor-workspace-contract`**.
- Plans and **`PLAN_TEMPLATE.md`** must pick verify targets from this table — do not default every plan close to ARM-on-x86 (or x86-on-ARM) foreign smoke.

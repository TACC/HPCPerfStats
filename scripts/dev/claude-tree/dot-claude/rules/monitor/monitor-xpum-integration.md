---
paths:
  - "monitor/src/**/*intel_gpu*"
  - "monitor/src/**/*intel_gpu*/**"
  - "monitor/src/**/*xpum*"
  - "monitor/src/**/*xpum*/**"
  - "monitor/src/*intel_gpu*"
  - "monitor/src/*xpum*"
  - "monitor/tests/test_intel_gpu*"
  - "monitor/tests/test_xpum*"
  - "monitor/third_party/intel-xpum/**"
---
# Monitor: XPU Manager (XPUM) / xpumcli integration

Intel XPU Manager (libxpum) / xpumcli integration for intel_gpu / PVC

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

## Scope

- **`intel_gpu`** is optional and gated at **configure** (`--enable-intel-gpu` / `MONITOR_WITH_INTEL_GPU` / `AM_CONDITIONAL([INTEL_GPU])`).
- Compile **only** against vendored headers in **`third_party/intel-xpum/`** (pinned XPUM **1.2.33**). Do **not** use system `/usr/include` for the monitor build.
- **Default backend: `xpumcli`** (short-lived `fork`/`exec` of `xpumcli discovery` + `dump`). No lasting `xpumInit` / `libxpum` in the daemon — avoids Stampede3 PVC **~16 TiB VSZ**, hundreds of **`i915.gem`** maps, GuC error-capture pressure, and libxpum segfaults in `hpcperfstatsd`.
- **Opt-in backend: `libxpum`** via conf **`intel_gpu_backend libxpum`** or **`HPCPERFSTATS_INTEL_GPU_BACKEND=libxpum`**. Runtime **`dlopen`** in `xpum_gpu_dyn.c` (paths `/usr/lib64/libxpum.so`, …; override **`HPCPERFSTATS_XPUM_LIB`**). No link-time `-lxpum`. Document GuC/VSIZE/segfault risk.

## Lifecycle (xpumcli default)

- Bounded capture (BeeGFS-style pipe + timeout, ~8 s) of `xpumcli discovery` then `xpumcli dump -d <ids> -m 0,1,2,3,4,5,9,17,18,31,35 -i 1 -n 1` (`INTEL_GPU_XPUMCLI_DUMP_METRICS` in `intel_gpu_xpumcli.h`; dump **31** = compute engine group utilization -> `compute_engine_util`, max over tiles).
- Parse CSV by header names; publish existing KEYS. Dump power ID **1** → `power_usage` (not API `XPUM_STATS_POWER` = 4). Dump memory used is already **MiB**.
- PCIe / Xe Link emit the `NOT_BUILT` value sentinel on the xpumcli path (dump exposes throughput, not the cumulative counters used by libxpum); a metric the dump or XPUM did not return emits `NOT_PRESENT`, never 0 (`src/stats_sentinel.h`).
- **`N/A` sentinel**: a dump field printed `N/A` (or empty) is unparsed and its key is `NOT_PRESENT` for that collect only, so it reports again without a restart. PVC GFX firmware older than the XPUM minimum `PVC2_1.23423` prints `N/A` for EU Array Active (`sm_active`); firmware at or above that minimum reports it with no code change. Do not substitute 0 or drop the key.
- Backend failure (either backend) never disables the type: rows keep emitting, `BACKEND_ERROR` on a failed attempt, `BACKOFF` during the `INTEL_GPU_BACKOFF_SEC` cooldown armed after `INTEL_GPU_MISS_STREAK_MAX` misses; device ids are the last discovered ones, else the sysfs Data Center GPU Max count (`intel_gpu_pci.c`, mirrored by `probe_intel_gpu_devices`); never crash the daemon.

## Lifecycle (libxpum opt-in)

- Before `xpumInit`: `setenv(..., 1)` for `XPUM_DISABLE_PERIODIC_METRIC_MONITOR=1` and `XPUM_METRICS=0,1,4,6-10,15,30,34,35,36` (1.2.33-safe: IDs 0-36 only; compute engine group **15** -> `compute_engine_util`, memory temp **30** for PVC).
- Init → `xpumGetDeviceList` → realtime / stats fallback / fabric Xe Link (same as pre-xpumcli).
- Prefer **device-level** rows when tied; merge tiles; package power = device POWER or sum of tile POWERS (larger wins).

## Detection / disable

- PCI: `gpu_pci_line_indicates_intel_datacenter_gpu()` — Ponte Vecchio / Data Center GPU Max / `[8086:0bd5]`.
- Force: **`HPCPERFSTATS_FORCE_INTEL_GPU`**.
- Ops disable (proven to clear GEM/VSZ): **`disable_types intel_gpu`**, **`--disable-types`**, **`HPCPERFSTATS_DISABLE_TYPES`**. Startup logs **Disabled types** alongside Enabled.

## Testing

- Schema: `test_intel_gpu_schema_contract.c`
- libxpum publish: `test_intel_gpu_publish.c` (sets `HPCPERFSTATS_INTEL_GPU_BACKEND=libxpum`; asserts default path never `xpumInit`)
- xpumcli parse: `test_intel_gpu_xpumcli_parse.c`
- Dyn stubs: `test_xpum_gpu_dyn.c`

## Overlap

- **monitor-dcgm-integration** — do not mix XPUM into DCGM sessions.
- **monitor-shm-validation-probe-parity** — device ids `"0"`..`"N-1"`.
- **monitor-jitter-and-fidelity-priority** — no Level Zero metric streamer; xpumcli timeout bounded.

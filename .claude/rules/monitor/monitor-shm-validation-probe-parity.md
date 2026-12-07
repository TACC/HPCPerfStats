---
paths:
  - "monitor/scripts/build_message_expectations.py"
  - "monitor/scripts/emit_build_capabilities.py"
  - "monitor/scripts/lib/**"
  - "monitor/scripts/lib/device_validate.py"
  - "monitor/scripts/lib/host_live_probes.py"
  - "monitor/scripts/lib/live_spot_check.py"
  - "monitor/scripts/validate_shm_messages.py"
  - "monitor/src/beegfs.c"
  - "monitor/src/block.c"
  - "monitor/src/cpu.c"
  - "monitor/src/ib.c"
  - "monitor/src/intel_gpu.c"
  - "monitor/src/intel_spr_imc.c"
  - "monitor/src/mem.c"
  - "monitor/src/net.c"
  - "monitor/src/numa.c"
  - "monitor/src/opa.c"
  - "monitor/src/x86_uncore_perf.c"
  - "monitor/tests/expected/capabilities_*"
  - "monitor/tests/expected/capabilities_*/**"
  - "monitor/tests/expected/expectations_*"
  - "monitor/tests/expected/expectations_*/**"
  - "monitor/tests/expected/shm_*"
  - "monitor/tests/expected/shm_*/**"
  - "monitor/tests/test_shm_message_correctness.sh"
  - "monitor/tests/test_shm_validation_lib.py"
---
# Monitor: shm validation probe parity with collectors

Keep shm validation probes in sync with monitor collector device enumeration

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

When a monitor collector changes which `dev` values it emits (or how it reads live sources), update Python validation in the same change so `build_message_expectations.py` / `validate_shm_messages.py` stay aligned.

Source of truth for device sets: the C collector (`get_current_stats`, `sys_iter_for_each`, cache rebuild logic).
Mirror in Python: `scripts/lib/host_live_probes.py` -> `default_devices_for_type()` (manifest `types[].devices`) and any matching logic in `live_spot_check.py`.

Do not invent probe filters (e.g. skipping `lo`) unless the C collector does the same.

## Parity table (extend when adding types)

| Type | C source | `dev` semantics | Probe |
| --- | --- | --- | --- |
| `host_net` | `net.c` | `IFF_UP` ifaces under `/sys/class/net` (includes `lo` when up) | `probe_net_devices()` reads `flags` |
| `host_mem` | `mem.c` | NUMA node id (`nodeN` -> `N`) | `probe_numa_node_devices()` |
| `host_numa` | `numa.c` | NUMA node id | `probe_numa_node_devices()` |
| `host_cpu` | `cpu.c` | logical CPU index from `/proc/stat` | `probe_cpu_devices()` |
| `host_cpu_hw` | `cpu_counter_metrics.c` (+ `arm_core_perf.c` on aarch64) | logical CPU index (same as `host_cpu`) | `probe_cpu_devices()`; Grace keys via `papi_shm_validate.py` |
| `host_block` | `block.c` | block device names from `/proc/diskstats` | `probe_block_devices()` |
| `host_ib` | `ib.c` / `ib_family.c` | `hca.port` from sysfs (non-`hfi1_*`); collectible + InfiniBand `link_layer` when present | `probe_ib_devices()` |
| `host_opa` | `opa.c` | `hfi1_N/P` (slash); collectible ports only (`ib_port_collectible`) | `probe_opa_devices()` |
| `host_nfs` | `nfs.c` | NFS mount path (`mnt` token) from mountstats | `probe_nfs_mount_devices()` |
| `lustre_*` | `osc.c` / `mdc.c` / `llite.c` | Lustre mount path via OBD->lov map; `lustre_llite` also `/sys/fs/lustre/llite` capacity | `probe_lustre_obd_devices()` (proc first; sysfs llite fallback) |
| `host_tmpfs` | `tmpfs.c` | `/tmp` when tmpfs | `probe_tmpfs_devices()` |
| `nvidia_gpu` | `nvidia_gpu.c` | `"0"`..`"N-1"`, one row per GPU NVML / DCGM enumerates (`nvmlDeviceGetCount_v2` / `dcgmGetAllSupportedDevices`); a GPU the driver cannot use keeps its `/dev/nvidiaN` node but gets no row | `probe_nvidia_gpu_devices()` (`nvidia-smi -L` `GPU <n>:` count; non-zero exit -> none; `probe_nvidia_device_nodes()` only when nvidia-smi is missing or times out); live spot NOTEs device nodes beyond the usable count |
| `host_power_socket` | `arm_power_hwmon.c` / `arm_power_socket.c` | socket `"0"`..`"N-1"`; one row per socket that has an ACPI `<CPU\|Grace\|SysIO\|Module> Power Socket <N>` hwmon meter (`power1_oem_info`/`power1_label` + `power1_average`; EL10 `hwmonN/`, EL9 `hwmonN/device/`); live watts from `power1_average` µW | `probe_power_socket_devices()`, `probe_power_socket_watts()` (shared `_power_socket_meters()` scan) |
| `intel_gpu` | `intel_gpu.c` | `"0"`..`"N-1"` XPUM device id | `probe_intel_gpu_devices()` |
| `intel_x86_uncore_imc_{skx,icx,spr,emr,gnr,srf}`, `amd_x86_uncore_df_{rome,milan,genoa,turin}` | `x86_uncore_perf.c` (profiles in `intel_*_imc.c`, `amd_x86_uncore_df.c`) | one row per sysfs perf PMU instance: `mbox<N>` per `uncore_imc_<N>` (ICX: `mdev<N>`), SPR / EMR also `hbm<N>` per `uncore_hbm_<N>` (up to 32 HBM rows); AMD `df` when the `amd_df` PMU exists | `probe_x86_uncore_devices()` (`_X86_UNCORE_ROWS`; perf devices dir, no EDAC) |
| singleton types | `ps.c`, `vm.c`, ... | `"-"` | `["-"]` in `default_devices_for_type` |

Manifest build: `build_message_expectations.py` unions probe lists with devices observed in shm (`merge_device_lists` + `observed_devices_from_shm`) so stale `["-"]` probes cannot fail live validation.

## Required workflow

1. Read the collector - find how rows are keyed before editing probes or `device_validate.py`.
2. Update `host_live_probes.py` - match enumeration, naming, and filters exactly.
3. Update `device_validate.py` / `live_spot_check.py` when row-count or compare rules depend on device shape.
4. Regression test - extend `tests/test_shm_validation_lib.py` (mock sysfs/proc or table-driven payload). every-error-regression-test.
5. Run `tests/test_shm_validation_lib.sh` and `make check` (`check-local`).

## Other collector changes

| Change kind | Also update |
| --- | --- |
| New schema keys / units / scaling (e.g. load x100) | `live_spot_check.py`, `value_plausibility.py`, `papi_shm_validate.py` (Grace direct-perf keys), synthetic fixture if needed |
| Tier gating (`@fast`/`@full`, `,R=S`) | `row_validate.py`, monitor-collect-tier-gating |
| Emit shape / host token position | monitor-workspace-contract, `listend_contract.py` |

Cross-links: monitor-shm-message-correctness, monitor-debug-shm, every-error-regression-test.

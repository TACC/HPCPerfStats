#!/usr/bin/env python3
"""
Emit variableMetadataMonitorEvents.ts from HPCPerfStats/monitor schema KEYS
macros.

Attributes:
  DESC: Attribute.
  EXTRA_EVENT_NAMES: Consumer-known events always listed (``host_power_socket``
    keys, monitor 3.1 Grace ``arm_fp_*_spec`` keys, ``nvidia_gpu`` pipe and
    ``intel_gpu`` compute engine busy keys), independent of the checked-out
    monitor tree.
  HISTORICAL_EVENT_NAMES: Attribute.
  MARKERS: Attribute.
  MONITOR_SRC: Attribute.
  OUT: Attribute.
  REPO: Attribute.
  RETIRED_EVENT_NAMES: Attribute.
  SKIP_NAMES: Attribute.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]
MONITOR_SRC = REPO / "monitor" / "src"
OUT = Path(__file__).resolve().parent / "variableMetadataMonitorEvents.ts"
SKIP_NAMES = frozenset({"uint32_t", "uint64_t", "k", "t", "m", "f", "n"})
# Retired monitor collectors (KNL/MIC, legacy PascalCase aliases); omitted from MONITOR_EVENT_METADATA.
RETIRED_EVENT_NAMES = frozenset(
  {
    "mem_uops_retired_all_loads_knl",
    "mem_uops_retired_l2_hit_loads_knl",
    "VL15_dropped",
  }
)
# Removed from current monitor KEYS but still present in historical host_data; keep UI tooltips.
HISTORICAL_EVENT_NAMES = frozenset(
  {
    "vl15_dropped",
    # Retired in monitor round 2 (D33/D36); archive history only.
    "dcgm_cpu_power_util_w",
    "dcgm_cpu_power_limit_w",
    "module_power_usage",
    "sysio_power_usage",
    # host_ib MAD PortCountersExtended keys (removed_legacy_events.host_ib).
    "port_select",
    "counter_select",
    "port_xmit_pkts",
    "port_rcv_pkts",
    "port_unicast_xmit_pkts",
    "port_unicast_rcv_pkts",
    "port_multicast_xmit_pkts",
    "port_multicast_rcv_pkts",
    # host_cpu_hw 3.1 keys retired with cpu_counter_mode
    # (removed_legacy_events.host_cpu_hw).
    "mem_load_uops_retired_l1_hit",
    "mem_load_uops_retired_l2_hit",
    "mem_load_uops_retired_llc_hit",
    "l1d_replacement",
    "retired_branch_instr",
    "retired_misp_branch_instr",
    "ls_dispatch",
  }
)
# Consumer-known events listed even before a monitor tree with their KEYS is
# checked out (host_power_socket, monitor round 2 D31/D32).
EXTRA_EVENT_NAMES = frozenset(
  {
    "cpu_power_w",
    "socket_power_w",
    "sysio_power_w",
    "module_power_w",
    # Grace host_cpu_hw FP instruction counts (monitor 3.1, cpu-precision D1).
    "arm_fp_dp_spec",
    "arm_fp_sp_spec",
    "arm_fp_hp_spec",
    # PMU sharing counter-time lifetimes (monitor 3.1, Grace and x86).
    "pmu_enabled_time",
    "pmu_running_time",
    "pmu_solo_running_time",
    # nvidia_gpu pipe busy ratios (monitor 3.1): integer pipe, FP64 tensor core.
    "integer_active",
    "tensor_dmma_active",
    # intel_gpu (PVC) compute engine group busy percent, max over tiles.
    "compute_engine_util",
  }
)

MARKERS = (
  "#define KEYS",
  "#define ARM_IMC_KEYS",
  "#define ARM_AARCH64_IMC_KEYS",
  "#define INTEL_ICX_IMC_KEYS",
  "#define INTEL_SKX_IMC_KEYS",
  "#define INTEL_SPR_IMC_KEYS",
  "#define AMD_X86_UNCORE_DF_KEYS",
  "#define CPU_COUNTER_METRICS_KEYS",
  "#define EVENT_KEYS",
  "#define BYTE_KEYS",
  "#define XPRT_KEYS",
)


def extract_x_keys(lines: list[str]) -> set[str]:
  """
  Extract x keys.

  Args:
    lines (list[str]): Sequence for lines.

  Returns:
    set[str]: set[str] produced by this call.

  Examples:
    >>> extract_x_keys([])  # doctest: +SKIP
  """
  out: set[str] = set()
  for line in lines:
    # A one-line ``#define KEYS X(...)`` carries keys after the macro name.
    s = re.sub(r"^#\s*define\s+\w+", "", line.strip())
    if s.startswith("#"):
      continue
    # KEYS macros often put multiple X(name, ...) entries on one continuation line.
    for k in re.findall(r"X\(\s*([A-Za-z0-9_]+)\s*,", s):
      if k not in SKIP_NAMES and len(k) >= 2:
        out.add(k)
  return out


def macro_block(lines: list[str], start: int) -> list[str]:
  """
  Macro block.

  Args:
    lines (list[str]): Sequence for lines.
    start (int): Integer value for start.

  Returns:
    list[str]: list[str] produced by this call.

  Examples:
    >>> macro_block([], 0)  # doctest: +SKIP
  """
  block: list[str] = []
  for j in range(start, min(start + 200, len(lines))):
    block.append(lines[j])
    if j > start and lines[j].strip().startswith("#endif"):
      break
    if j > start and lines[j].strip().startswith("static "):
      break
    if j > start and lines[j].strip().startswith("struct stats_type"):
      break
  return block


def collect_all_names() -> set[str]:
  """
  Collect the all names.

  Returns:
    set[str]: set[str] produced by this call.

  Examples:
    >>> collect_all_names()  # doctest: +SKIP
  """
  names: set[str] = set()
  for path in [
    *sorted(MONITOR_SRC.glob("*.c")),
    *sorted(MONITOR_SRC.glob("*.h")),
  ]:
    text_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(text_lines):
      st = line.strip()
      if not any(st.startswith(m) for m in MARKERS):
        continue
      names |= extract_x_keys(macro_block(text_lines, i))
  for op in ("READ", "WRITE"):
    for suf in ("ops", "timeouts", "queue", "rtt"):
      names.add(f"{op}_{suf}")
  for i in range(8):
    names.add(f"MBW_CHANNEL_{i}")
  # Intel legacy FP proxy events (analysis/utils.py); may appear in host_data when programmed.
  names.update(("SSE_DOUBLE_SCALAR", "SSE_DOUBLE_PACKED", "SIMD_DOUBLE_256"))
  return names


DESC: dict[str, str] = {
  "user": "Cumulative CPU time in user mode (per-core counter; units per Linux /proc/stat, typically jiffies).",
  "nice": "Cumulative CPU time in low-priority user mode.",
  "system": "Cumulative CPU time in kernel mode.",
  "idle": "Cumulative CPU idle time.",
  "iowait": "Cumulative CPU time waiting for block I/O.",
  "irq": "Cumulative CPU time handling hardware interrupts.",
  "softirq": "Cumulative CPU time in softirq bottom halves.",
  "rd_sectors": "Sectors read from the block device (512-byte sectors, Linux sysfs block stat).",
  "wr_sectors": "Sectors written to the block device (512-byte sectors).",
  "rd_ios": "Completed read I/O operations.",
  "wr_ios": "Completed write I/O operations.",
  "rd_merges": "Read requests merged with the in-queue I/O queue.",
  "wr_merges": "Write requests merged with the in-queue I/O queue.",
  "rd_ticks": "Time spent on read I/O (milliseconds).",
  "wr_ticks": "Time spent on write I/O (milliseconds).",
  "io_ticks": "Time the disk queue was actively servicing I/O (milliseconds).",
  "time_in_queue": "Accumulated time requests spent in the I/O scheduler queue (milliseconds).",
  "in_flight": "Number of I/O requests currently in flight to the device.",
  "rx_bytes": "Bytes received (Ethernet per-interface sysfs, or another type-disambiguate with host_data.type).",
  "tx_bytes": "Bytes transmitted (Ethernet per-interface sysfs, Lustre LNET, or other type-use host_data.type).",
  "rx_packets": "Packets received (per-interface sysfs).",
  "tx_packets": "Packets transmitted.",
  "rx_errors": "Receive errors reported by the driver.",
  "tx_errors": "Transmit errors reported by the driver.",
  "rx_dropped": "Receive drops (kernel or driver).",
  "tx_dropped": "Transmit drops.",
  "collisions": "Ethernet collision counter (half-duplex legacy).",
  "multicast": "Multicast packet counter (receive path; naming varies by driver).",
  "port_xmit_data": "InfiniBand counter: payload transmitted, counted in 4-byte words (kernel sysfs).",
  "port_rcv_data": "InfiniBand counter: payload received, counted in 4-byte words (kernel sysfs).",
  "port_xmit_packets": "InfiniBand packets transmitted (kernel sysfs 64-bit counter; source of IB packet size and rate metrics).",
  "port_rcv_packets": "InfiniBand packets received (kernel sysfs 64-bit counter; source of IB packet size and rate metrics).",
  "port_xmit_pkts": "Packets transmitted (retired IB MAD extended counter; historical data only, read low where fabric management resets port counters).",
  "port_rcv_pkts": "Packets received (retired IB MAD extended counter; historical data only, read low where fabric management resets port counters).",
  "port_select": "IB MAD extended counter query selector field (retired; historical data only).",
  "counter_select": "IB MAD extended counter query selector field (retired; historical data only).",
  "port_unicast_xmit_pkts": "Unicast packets transmitted (retired IB MAD extended counter; historical data only).",
  "port_unicast_rcv_pkts": "Unicast packets received (retired IB MAD extended counter; historical data only).",
  "port_multicast_xmit_pkts": "Multicast packets transmitted (retired IB MAD extended counter; historical data only).",
  "port_multicast_rcv_pkts": "Multicast packets received (retired IB MAD extended counter; historical data only).",
  "port_rcv_remote_physical_errors": "InfiniBand inbound physical-layer error counter.",
  "port_rcv_switch_relay_errors": "InfiniBand switch relay errors on received traffic.",
  "port_xmit_discards": "Packets not transmitted because the port was down or congested.",
  "port_xmit_wait": "Time waiting for credits or arbitration (vendor-specific units).",
  "symbol_error": "Minor link symbol errors on InfiniBand.",
  "vl15_dropped": "Retired InfiniBand VL 15 dropped-frame counter (historical host_data only; no longer emitted by the monitor).",
  "sw_rx_bytes": "IB switch-port received payload bytes (MAD extended 64-bit counters).",
  "sw_rx_packets": "IB switch-port received packets.",
  "sw_tx_bytes": "IB switch-port transmitted payload bytes.",
  "sw_tx_packets": "IB switch-port transmitted packets.",
  "CAS_READS": "Memory-controller DRAM CAS read events (Intel uncore IMC or normalized ARM IMC), used for DRAM bandwidth.",
  "CAS_WRITES": "Memory-controller DRAM CAS write events.",
  "dram_cas_reads": "Memory-controller DRAM CAS read events (Intel uncore IMC or normalized ARM IMC), used for DRAM bandwidth.",
  "dram_cas_writes": "Memory-controller DRAM CAS write events.",
  "FLOPS": "AMD core performance counter: retired SSE/AVX floating-point operations (family-specific event encoding).",
  "MERGE": "AMD PMC auxiliary counter used with merged FLOPS counting.",
  "BRANCH_INST_RETIRED": "Retired branch instructions (AMD PMC).",
  "BRANCH_INST_RETIRED_MISS": "Retired mispredicted branches (AMD PMC).",
  "DISPATCH_STALL_CYCLES0": "Dispatch stall cycles (AMD event slot 0).",
  "DISPATCH_STALL_CYCLES1": "Dispatch stall cycles (AMD event slot 1).",
  "INST_RETIRED": "Instructions retired (fixed counter or MSR alias aligned with IA32_FIXED_CTR0).",
  "APERF": "Actual frequency clock ticks (MSR); with MPERF yields effective CPU frequency.",
  "MPERF": "Reference clock ticks while the core is active; pairs with APERF for frequency.",
  "FIXED_CTR0": "Intel fixed counter 0 (typically instructions retired).",
  "FIXED_CTR1": "Intel fixed counter 1 (typically unhalted core cycles).",
  "FIXED_CTR2": "Intel fixed counter 2 (typically reference cycles).",
  "FIXED_CTR": "Intel uncore fixed counter (IMC devices; meaning per uncore setup).",
  "DF_CTR0": "AMD Data Fabric performance counter 0 (or zero-filled placeholder in unified schema).",
  "DF_CTR1": "AMD Data Fabric performance counter 1.",
  "DF_CTR2": "AMD Data Fabric performance counter 2.",
  "DF_CTR3": "AMD Data Fabric performance counter 3.",
  "ARM_EST_FLOPS": "Synthetic cumulative floating-point work estimate for ARM/DCGM-backed paths (monitor-derived).",
  "ARM_DRAM_BW_BYTES": (
    "Legacy alias for arm_dram_bw_bytes (synthetic DRAM byte traffic)."
  ),
  "arm_dram_bw_bytes": (
    "Synthetic cumulative DRAM byte traffic estimate for ARM/DCGM-backed paths "
    "(monitor-derived)."
  ),
  "DCGM_CPU_POWER_UTIL_W": "Per-socket CPU power draw from DCGM on Grace/superchip hosts (watts; replicated per logical CPU in that socket).",
  "DCGM_CPU_POWER_LIMIT_W": "Per-socket CPU power limit from DCGM when exposed (watts).",
  "FP_ARITH_INST_RETIRED_SCALAR_DOUBLE": "Intel PMU: scalar double-precision floating-point arithmetic instructions retired (Intel SDM). Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "FP_ARITH_INST_RETIRED_128B_PACKED_DOUBLE": "Intel PMU: 128-bit packed double-precision FP arithmetic instructions retired. Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "FP_ARITH_INST_RETIRED_256B_PACKED_DOUBLE": "Intel PMU: 256-bit packed double-precision FP arithmetic instructions retired. Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "FP_ARITH_INST_RETIRED_512B_PACKED_DOUBLE": "Intel PMU: 512-bit packed double-precision FP arithmetic instructions retired. Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "FP_ARITH_INST_RETIRED_SCALAR_SINGLE": "Intel PMU: scalar single-precision FP arithmetic instructions retired. Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "FP_ARITH_INST_RETIRED_128B_PACKED_SINGLE": "Intel PMU: 128-bit packed single-precision FP arithmetic instructions retired. Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "FP_ARITH_INST_RETIRED_256B_PACKED_SINGLE": "Intel PMU: 256-bit packed single-precision FP arithmetic instructions retired. Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "FP_ARITH_INST_RETIRED_512B_PACKED_SINGLE": "Intel PMU: 512-bit packed single-precision FP arithmetic instructions retired. Historical intel_x86_pmc_* rows: ingest applied the schema lane factor, so stored values are FLOPs.",
  "tensor_active": (
    "GPU tensor/matrix pipe activity as percent in monitor output. "
    "On `nvidia_gpu` this comes from DCGM PROF; `amd_gpu` shares the same KEY name with a slimmer schema."
  ),
  "gpu_util": (
    "GPU utilization percent. Populated from DCGM on `nvidia_gpu`; from GPUPerfAPI (or stub zeros) on `amd_gpu`."
  ),
  "mem_util": (
    "GPU memory copy/engine utilization percent. DCGM on `nvidia_gpu`; same field exists on `amd_gpu` when the backend is wired."
  ),
  "gpu_mem_bw_bytes_rate": (
    "Estimated GPU memory bandwidth (bytes/s) from the monitor model. DCGM-backed on `nvidia_gpu`; `amd_gpu` uses the same schema key."
  ),
  "power_usage": "GPU power draw (watts). DCGM on `nvidia_gpu`; device-reported path on `amd_gpu` when available.",
  "sysio_power_usage": (
    "Retired `nvidia_gpu` SysIO power (watts, DCGM), present only in data from monitors before round 2; "
    "SysIO power is now `sysio_power_w` on `host_power_socket`."
  ),
  "module_power_usage": (
    "Retired `nvidia_gpu` module power (watts, DCGM), present only in data from monitors before round 2; "
    "module power is now `module_power_w` on `host_power_socket` and older rows still feed the node power estimate."
  ),
  "dcgm_cpu_power_util_w": (
    "Retired Grace `host_cpu_hw` socket power copied onto every CPU (watts), present only in data from monitors "
    "before round 2 (it read 0 on Horizon GB200); socket power is now `host_power_socket`."
  ),
  "dcgm_cpu_power_limit_w": (
    "Retired Grace `host_cpu_hw` CPU power limit (watts), always 0 because Grace does not expose the limit; "
    "present only in data from monitors before round 2."
  ),
  # host_power_socket (monitor round 2): one row per CPU socket, dev = socket id.
  "cpu_power_w": (
    "Per-socket CPU core rail power in watts from the ACPI `CPU Power Socket N` meter (`host_power_socket`, "
    "one row per socket; 0 when the node has no such meter)."
  ),
  "socket_power_w": (
    "Per-socket whole-socket power in watts from the ACPI `Grace Power Socket N` meter (`host_power_socket`); "
    "summed over sockets for the node power estimate when no module meter is present."
  ),
  "sysio_power_w": (
    "Per-socket SoC (SysIO) rail power in watts from the ACPI `SysIO Power Socket N` meter (`host_power_socket`)."
  ),
  "module_power_w": (
    "Per-socket whole-module power in watts from the ACPI `Module Power Socket N` meter on GH200 "
    "(`host_power_socket`; 0 where absent); when above 0 it is the node power estimate by itself."
  ),
  "temperature": "GPU temperature (degrees C). DCGM on `nvidia_gpu`; `amd_gpu` when GPUPerfAPI supplies it.",
  "fp64_active": (
    "FP64 pipe activity ratio as percent. DCGM PROF on `nvidia_gpu`; same semantic field on `amd_gpu` (wave/SM naming differs)."
  ),
  "tensor_imma_active": "Tensor-core IMMA (INT8/INT4) pipe busy percent on `nvidia_gpu`.",
  "tensor_hmma_active": (
    "Tensor-core HMMA pipe busy percent on `nvidia_gpu`; one counter for FP16, BF16, TF32 and FP8 "
    "matrix math, so it does not say which of those precisions ran."
  ),
  "tensor_dmma_active": (
    "Tensor-core DMMA (FP64 matrix) pipe busy percent on `nvidia_gpu`; real on Hopper and Blackwell "
    "(GPM path, monitor 3.1), counter not present on the DCGM path (A100, monitor 3.0)."
  ),
  "tensor_dfma_active": (
    "FP64 FMA pipe busy percent on `nvidia_gpu` (DCGM PROF DFMA); equal to fp64_active on Hopper and "
    "Blackwell, so it is not a separate tensor pipe."
  ),
  "integer_active": (
    "Integer pipe busy percent on `nvidia_gpu`; on Hopper it is busy (about half) under FP work too, "
    "on Blackwell it stays near 0; absent on A100."
  ),
  "compute_engine_util": (
    "Compute engine group busy percent on `intel_gpu` (PVC, XPU Manager, max over tiles). "
    "Intel PVC jobs that ran on GPU firmware older than PVC2_1.23423 may show incorrect values."
  ),
  "fp32_active": "FP32 pipe activity percent (DCGM PROF on NVIDIA; shared KEY on `amd_gpu`).",
  "fp16_active": "FP16 pipe activity percent (DCGM PROF on NVIDIA; shared KEY on `amd_gpu`).",
  "sm_active": "SM (or CU) activity percent: DCGM PROF on `nvidia_gpu`; GPUPerfAPI-style on `amd_gpu`.",
  "sm_occupancy": "Occupancy percent: DCGM warp occupancy on NVIDIA; AMD uses active-wave occupancy wording in schema.",
  "clocks_event_reasons": "GPU clock throttle reasons bitmask (DCGM on `nvidia_gpu`; same KEY on `amd_gpu` when populated).",
  "gpu_flops_rate": "Instantaneous estimated GPU FLOP/s (monitor model; both GPU types expose this KEY).",
  "gpu_flops": "Cumulative estimated GPU FLOPs (monitor-integrated model; both GPU types).",
  "gpu_mem_read_bytes": "Cumulative estimated GPU memory read bytes (model; shared `amd_gpu` / `nvidia_gpu` schema).",
  "gpu_mem_write_bytes": "Cumulative estimated GPU memory write bytes (model; shared schema).",
  "gpu_mem_total_bytes": "Cumulative estimated GPU memory traffic bytes (model; shared schema).",
  "gpu_io_link_total_bytes": (
    "NVIDIA-only (`nvidia_gpu` / DCGM): cumulative PCIe plus NVLink bytes from DCGM PROF link counters (not HBM/VRAM traffic). "
    "This KEY is not in `amd_gpu.h`; the AMD monitor schema stops at `gpu_mem_total_bytes` plus `gpu_count`."
  ),
  "gpu_count": (
    "GPU device count for the monitor row. DCGM-visible GPU count on `nvidia_gpu`; `amd_gpu` schema documents a stub row count (often 1)."
  ),
  "mem_total_mb": "Total GPU framebuffer memory (MB), device-reported (shared `nvidia_gpu` / `amd_gpu` KEY).",
  "mem_used_mb": "Used GPU framebuffer memory (MB), device-reported (shared `nvidia_gpu` / `amd_gpu` KEY).",
  "numa_hit": "NUMA allocations satisfied on the preferred node (/sys/.../numastat).",
  "numa_miss": "NUMA allocations that missed the preferred node (numastat).",
  "numa_foreign": "Pages counted as foreign to the allocating node.",
  "interleave_hit": "NUMA interleave policy hits.",
  "local_node": "Local-node memory accesses (numastat).",
  "other_node": "Remote-node memory accesses (numastat).",
  "PortXmitData": "Intel Omni-Path port counter: data transmitted.",
  "PortRcvData": "Intel Omni-Path port counter: data received.",
  "PortXmitPkts": "OPA packets transmitted.",
  "PortRcvPkts": "OPA packets received.",
  "PortMulticastXmitPkts": "OPA multicast packets transmitted.",
  "PortMulticastRcvPkts": "OPA multicast packets received.",
  "PortXmitWait": "OPA wait or stall counter related to credits or arbitration.",
  "SwPortCongestion": "OPA switch congestion indicator.",
  "PortRcvFECN": "OPA forward explicit congestion notifications received.",
  "PortRcvBECN": "OPA backward explicit congestion notifications received.",
  "PortXmitTimeCong": "OPA time spent in congestion-related transmit delay.",
  "PortXmitWastedBW": "OPA bandwidth lost to congestion or backpressure.",
  "PortXmitWaitData": "OPA data-volume related wait counter.",
  "PortRcvBubble": "OPA bubble / idle counter on receive path.",
  "PortMarkFECN": "OPA FECN marks applied.",
  "PortErrorCounterSummary": "OPA aggregated port error summary counter.",
  "sw_port_congestion": "OPA switch congestion indicator.",
  "port_rcv_fecn": "OPA forward explicit congestion notifications received.",
  "port_rcv_becn": "OPA backward explicit congestion notifications received.",
  "port_xmit_time_cong": "OPA time spent in congestion-related transmit delay.",
  "port_xmit_wasted_bw": "OPA bandwidth lost to congestion or backpressure.",
  "port_xmit_wait_data": "OPA data-volume related wait counter.",
  "port_rcv_bubble": "OPA bubble / idle counter on receive path.",
  "port_mark_fecn": "OPA FECN marks applied.",
  "port_error_counter_summary": "OPA aggregated port error summary counter.",
  "msgs_alloc": "Lustre LNET: messages currently allocated.",
  "msgs_alloc_max": "LNET high-water mark of allocated messages.",
  "errors": "LNET error counter.",
  "tx_msgs": "LNET messages transmitted.",
  "rx_msgs": "LNET messages received.",
  "route_msgs": "LNET routed messages (routers).",
  "rx_msgs_dropped": "LNET receive messages dropped.",
  "route_bytes": "LNET routed bytes.",
  "rx_bytes_dropped": "LNET receive bytes dropped.",
  "delay": "NFS client delay events from /proc/self/mountstats.",
  "normal_read": "NFS normal read bytes.",
  "normal_write": "NFS normal write bytes.",
  "direct_read": "NFS direct I/O read bytes.",
  "direct_write": "NFS direct I/O write bytes.",
  "server_read": "NFS server-side read bytes (mountstats accounting).",
  "server_write": "NFS server-side write bytes.",
  "xprt_bad_xids": "NFS RPC transport bad XID count.",
  "xprt_req_u": "NFS transport accumulated in-flight request measure (kernel xprt stats).",
  "xprt_bklog_u": "NFS transport backlog utilization accumulator.",
  "READ_ops": "NFS READ RPC operation count (mountstats).",
  "WRITE_ops": "NFS WRITE RPC operation count.",
  "READ_timeouts": "NFS READ major timeouts.",
  "WRITE_timeouts": "NFS WRITE major timeouts.",
  "READ_queue": "NFS READ time queued before transmission (milliseconds).",
  "WRITE_queue": "NFS WRITE time queued before transmission (milliseconds).",
  "READ_rtt": "NFS READ round-trip time (milliseconds).",
  "WRITE_rtt": "NFS WRITE round-trip time (milliseconds).",
  "VmPeak": "Peak virtual memory size (kB) for a sampled process.",
  "VmSize": "Current virtual memory size (kB).",
  "VmLck": "Locked memory (kB).",
  "VmHWM": "Peak resident set size (kB)-used for memory high-water style metrics.",
  "VmRSS": "Current resident set size (kB).",
  "VmData": "Data segment size (kB).",
  "VmStk": "Stack size (kB).",
  "VmExe": "Executable code size (kB).",
  "VmLib": "Shared library mapping size (kB).",
  "VmPTE": "Page table entries footprint (kB).",
  "VmSwap": "Swapped-out anonymous memory (kB).",
  "Threads": "Thread count from sampled process status.",
  "Uid": "User ID of sampled process.",
  "load_1": "One-minute load average (monitor often scales by 100; see unit metadata).",
  "load_5": "Five-minute load average.",
  "load_15": "Fifteen-minute load average.",
  "ctxt": "Context switches (global, from /proc/stat via ps stats type).",
  "processes": "Processes created (forks) from /proc/stat.",
  "nr_running": "Runnable tasks on the run queue (ps/global stat).",
  "nr_threads": "Thread count from global /proc/stat-derived ps sample.",
  "user_sum": "Intel Xeon Phi (MIC): aggregate user time across cores.",
  "nice_sum": "MIC: aggregate nice time.",
  "sys_sum": "MIC: aggregate system time.",
  "idle_sum": "MIC: aggregate idle time.",
  "jiffy_counter": "MIC: jiffy count at query time.",
  "num_cores": "MIC: number of cores.",
  "threads_core": "MIC: hardware threads per core.",
  "dentry_use": "VFS: directory cache entries in use (approximate from dentry-state).",
  "file_use": "VFS: open file handles in use (/proc/sys/fs/file-nr).",
  "inode_use": "VFS: inodes in use (inode-state).",
  "bytes_used": "Tmpfs: bytes used on the tmpfs mount.",
  "files_used": "Tmpfs: number of files in use on the mount.",
  "mem_used": "System V shared memory: total bytes used across segments.",
  "segs_used": "System V shared memory: number of segments in use.",
  "MSR_PKG_ENERGY_STATUS": "Intel RAPL MSR: package energy status (raw units).",
  "MSR_DRAM_ENERGY_STATUS": "Intel RAPL MSR: DRAM domain energy status.",
  "MSR_PP0_ENERGY_STATUS": "Intel RAPL MSR: PP0 (cores) energy status.",
  "MSR_PP1_ENERGY_STATUS": "Intel RAPL MSR: PP1 (uncore/GT when present) energy status.",
  "MSR_CORE_ENERGY_STAT": "Intel RAPL-related core energy (platform-specific naming).",
  "MSR_PKG_ENERGY_STAT": "Intel RAPL package energy status (alternate MSR naming).",
  "SSE_DOUBLE_SCALAR": "Intel core PMU: retired SSE/AVX double-precision scalar FP operations (legacy FLOP proxy).",
  "SSE_DOUBLE_PACKED": "Intel core PMU: retired SSE/AVX packed double-precision FP operations (legacy FLOP proxy).",
  "SIMD_DOUBLE_256": "Intel core PMU: retired 256-bit packed double-precision SIMD FP operations (legacy FLOP proxy).",
  # Lustre llite: /proc/fs/lustre/llite/*/stats (monitor llite.c; vfs_* KEYS).
  # Legacy opcode names kept for historical host_data tooltips.
  "alloc_inode": "Lustre llite: inode allocation operations counted in per-mount `/proc/fs/lustre/llite/*/stats`.",
  "close": "Lustre llite: `close(2)` operation count per mount (`/proc/fs/lustre/llite/*/stats`).",
  "create": "Lustre llite: file create operation count.",
  "dirty_pages_hits": "Lustre llite: dirty client-page cache hits (samples line in `/proc/fs/lustre/llite/*/stats`).",
  "dirty_pages_misses": "Lustre llite: dirty client-page cache misses; high misses vs hits can mean poor cache reuse.",
  "flock": "Lustre llite: advisory `flock` operation count.",
  "fsync": "Lustre llite: `fsync` operation count.",
  "getattr": "Lustre llite: getattr / stat-style metadata operation count.",
  "getxattr": "Lustre llite: `getxattr` syscall count.",
  "inode_permission": "Lustre llite: inode permission check count (security / ACL path activity).",
  "ioctl": "Lustre llite: `ioctl` operation count on this mount.",
  "link": "Lustre llite: hard `link` operation count.",
  "listxattr": "Lustre llite: `listxattr` syscall count.",
  "lookup": "Lustre llite: pathname `lookup` operation count.",
  "mkdir": "Lustre llite: `mkdir` operation count.",
  "mknod": "Lustre llite: `mknod` operation count.",
  "mmap": "Lustre llite: `mmap` operation count.",
  "open": "Lustre llite: `open(2)` operation count.",
  "osc_read": "Lustre llite: bytes attributed to OSC read path in llite stats (byte sum field; complements OSC counters).",
  "osc_write": "Lustre llite: bytes attributed to OSC write path in llite stats (byte sum field; complements OSC counters).",
  "read": "Lustre llite: `read(2)` syscall operation count (volume is in `read_bytes` / `vfs_read_bytes`).",
  "read_bytes": (
    "Cumulative bytes read on the Lustre client from llite or OSC `/proc/fs/lustre/*/stats` "
    "(legacy name; canonical emit is `vfs_read_bytes`)."
  ),
  "readdir": "Lustre llite: `readdir` operation count.",
  "removexattr": "Lustre llite: `removexattr` syscall count.",
  "rename": "Lustre llite: `rename` operation count.",
  "rmdir": "Lustre llite: `rmdir` operation count.",
  "seek": "Lustre llite: `seek` operation count.",
  "setattr": "Lustre llite: `setattr` metadata updates (mode/owner/size, etc.).",
  "setxattr": "Lustre llite: `setxattr` syscall count.",
  "statfs": "Lustre llite: `statfs` operation count.",
  "symlink": "Lustre llite: `symlink` creation operation count.",
  "truncate": "Lustre llite: `truncate` operation count.",
  "unlink": "Lustre llite: `unlink` operation count.",
  "write": "Lustre llite: `write(2)` syscall operation count (byte volume in `write_bytes` / `vfs_write_bytes`).",
  "write_bytes": (
    "Cumulative bytes written on the Lustre client from llite or OSC `/proc/fs/lustre/*/stats` "
    "(legacy name; canonical emit is `vfs_write_bytes`)."
  ),
  "vfs_read_ops": "Lustre llite: `read(2)` operation count (canonical vfs_* KEY; volume in `vfs_read_bytes`).",
  "vfs_write_ops": "Lustre llite: `write(2)` operation count (canonical vfs_* KEY; volume in `vfs_write_bytes`).",
  "vfs_read_bytes": "Lustre llite: cumulative bytes read on this client mount (canonical vfs_* KEY from `/proc/fs/lustre/llite/*/stats`).",
  "vfs_write_bytes": "Lustre llite: cumulative bytes written on this client mount (canonical vfs_* KEY).",
  "vfs_direct_read_bytes": "Lustre llite: cumulative direct-I/O read bytes on this mount.",
  "vfs_direct_write_bytes": "Lustre llite: cumulative direct-I/O write bytes on this mount.",
  "vfs_osc_read_bytes": "Lustre llite: bytes attributed to the OSC read path in llite stats.",
  "vfs_osc_write_bytes": "Lustre llite: bytes attributed to the OSC write path in llite stats.",
  "vfs_dirty_page_hits": "Lustre llite: dirty client-page cache hits.",
  "vfs_dirty_page_misses": "Lustre llite: dirty client-page cache misses.",
  "vfs_ioctl_ops": "Lustre llite: `ioctl` operation count on this mount.",
  "vfs_open_ops": "Lustre llite: `open(2)` operation count (canonical vfs_* KEY).",
  "vfs_close_ops": "Lustre llite: `close(2)` operation count (canonical vfs_* KEY).",
  "vfs_mmap_ops": "Lustre llite: `mmap` operation count (canonical vfs_* KEY).",
  "vfs_seek_ops": "Lustre llite: `seek` operation count (canonical vfs_* KEY).",
  "vfs_fsync_ops": "Lustre llite: `fsync` operation count (canonical vfs_* KEY).",
  "vfs_setattr_ops": "Lustre llite: `setattr` metadata updates (canonical vfs_* KEY).",
  "vfs_truncate_ops": "Lustre llite: `truncate` operation count (canonical vfs_* KEY).",
  "vfs_flock_ops": "Lustre llite: advisory `flock` operation count (canonical vfs_* KEY).",
  "vfs_getattr_ops": "Lustre llite: getattr / stat-style metadata operation count (canonical vfs_* KEY).",
  "vfs_statfs_ops": "Lustre llite: `statfs` operation count (canonical vfs_* KEY).",
  "vfs_alloc_inode_ops": "Lustre llite: inode allocation operations (canonical vfs_* KEY).",
  "vfs_setxattr_ops": "Lustre llite: `setxattr` syscall count (canonical vfs_* KEY).",
  "vfs_getxattr_ops": "Lustre llite: `getxattr` syscall count (canonical vfs_* KEY).",
  "vfs_listxattr_ops": "Lustre llite: `listxattr` syscall count (canonical vfs_* KEY).",
  "vfs_removexattr_ops": "Lustre llite: `removexattr` syscall count (canonical vfs_* KEY).",
  "vfs_inode_permission_ops": "Lustre llite: inode permission check count (canonical vfs_* KEY).",
  "vfs_readdir_ops": "Lustre llite: `readdir` operation count (canonical vfs_* KEY).",
  "vfs_create_ops": "Lustre llite: file create operation count (canonical vfs_* KEY).",
  "vfs_lookup_ops": "Lustre llite: pathname `lookup` operation count (canonical vfs_* KEY).",
  "vfs_link_ops": "Lustre llite: hard `link` operation count (canonical vfs_* KEY).",
  "vfs_unlink_ops": "Lustre llite: `unlink` operation count (canonical vfs_* KEY).",
  "vfs_symlink_ops": "Lustre llite: `symlink` creation operation count (canonical vfs_* KEY).",
  "vfs_mkdir_ops": "Lustre llite: `mkdir` operation count (canonical vfs_* KEY).",
  "vfs_rmdir_ops": "Lustre llite: `rmdir` operation count (canonical vfs_* KEY).",
  "vfs_mknod_ops": "Lustre llite: `mknod` operation count (canonical vfs_* KEY).",
  "vfs_rename_ops": "Lustre llite: `rename` operation count (canonical vfs_* KEY).",
  "fs_bytes_total": "Lustre llite mount capacity: total bytes from sysfs (gauge; not a rate).",
  "fs_bytes_free": "Lustre llite mount capacity: free bytes from sysfs (gauge).",
  "fs_bytes_avail": "Lustre llite mount capacity: available bytes for unprivileged users from sysfs (gauge).",
  "fs_files_total": "Lustre llite mount capacity: total inode count from sysfs (gauge).",
  "fs_files_free": "Lustre llite mount capacity: free inode count from sysfs (gauge).",
  # Lustre OSC: /proc/fs/lustre/osc/*/stats (monitor osc.c; req_waittime aggregation).
  "reqs": "Lustre OSC: sample count taken from `req_waittime` lines in `/proc/fs/lustre/osc/*/stats` (paired with `wait`).",
  "wait": (
    "Lustre OSC: cumulative microseconds from the `req_waittime` sum field in "
    "`/proc/fs/lustre/osc/*/stats` (use deltas with `reqs` for average wait in a window)."
  ),
  # InfiniBand base sysfs (monitor ib.c; /sys/class/infiniband/.../ports/.../counters).
  "excessive_buffer_overrun_errors": "InfiniBand port counter: excessive buffer overruns (base IB sysfs counters).",
  "link_downed": "InfiniBand port counter: failed link error recoveries (link went down; monitor comment in ib.c).",
  "link_error_recovery": "InfiniBand port counter: successful link error recovery events (monitor ib.c).",
  "local_link_integrity_errors": "InfiniBand port counter: local link integrity errors (hardware / cable quality).",
  # Linux netdev extended statistics (/sys/class/net/*/statistics; monitor net.c).
  "rx_compressed": "Linux netdev: received compressed frames (per-interface sysfs statistics).",
  "rx_crc_errors": "Linux netdev: frames received with CRC or FCS errors (physical layer or interference).",
  "rx_fifo_errors": "Linux netdev: receiver FIFO overrun errors.",
  "rx_frame_errors": "Linux netdev: framing errors (misaligned or malformed Ethernet frames).",
  "rx_length_errors": "Linux netdev: received frames with invalid length field.",
  "rx_missed_errors": "Linux netdev: packets missed by the receiver (often ring buffer exhaustion).",
  "rx_over_errors": "Linux netdev: receiver overrun errors.",
  "tx_aborted_errors": "Linux netdev: aborted transmissions (driver or hardware abort).",
  "tx_carrier_errors": "Linux netdev: loss of carrier during transmit (cable, duplex, or link partner).",
  "tx_compressed": "Linux netdev: transmitted compressed frames.",
  "tx_fifo_errors": "Linux netdev: transmit FIFO errors (underrun/overrun, driver dependent).",
  "tx_heartbeat_errors": "Linux netdev: heartbeat / half-duplex loss-of-carrier style errors.",
  "tx_window_errors": "Linux netdev: classic transmitter window errors on outbound frames.",
  # Grace / ARM host_cpu_hw: util x clock fail-soft cycles; measured direct-perf
  # cycles (monitor 3.1, scaled) replace them when the counter is open.
  "mperf": (
    "Reference cycles (wall/TSC-like). Grace fail-soft: ref = clock_khz * delta_t_us / 1000; "
    "measured core cycles replace it when the cycle counter is open (monitor 3.1, emitted modulo 2^48); "
    "on x86, MSR/FIXED reference cycle counters rename to this key."
  ),
  "aperf": (
    "Active cycles (util-scaled). Grace fail-soft: act = mperf * (util_total / 100); "
    "measured core cycles replace it when the cycle counter is open (monitor 3.1, emitted modulo 2^48); "
    "on x86, MSR/FIXED actual/unhalted cycle counters rename to this key."
  ),
  "cpu_clock_est_cycles": (
    "Active cycles (same as aperf under the Grace util-scaled fail-soft estimate); "
    "measured core cycles replace it when the cycle counter is open (monitor 3.1, 64-bit)."
  ),
  "arm_est_flops": (
    "Grace host_cpu_hw: measured floating-point operations (FP_FIXED_OPS_SPEC + "
    "FP_SCALE_OPS_SPEC) since monitor 3.1; older rows are 0. Does not include "
    "arm_int8_ops / arm_int16_ops. Under cpu_counter_mode reduced a CPU "
    "reads PMU_CONTENDED (-13) while another program holds its counters."
  ),
  "arm_int8_ops": (
    "Grace host_cpu_hw: INT8 SVE instructions from ASE_SVE_INT8_SPEC (real "
    "counts since monitor 3.1; older rows are 0); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "arm_int16_ops": (
    "Grace host_cpu_hw: INT16 SVE instructions from ASE_SVE_INT16_SPEC (real "
    "counts since monitor 3.1; older rows are 0); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "arm_fp_dp_spec": (
    "Grace host_cpu_hw: speculatively executed FP64 instructions (FP_DP_SPEC, "
    "scaled for counter sharing; monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "arm_fp_sp_spec": (
    "Grace host_cpu_hw: speculatively executed FP32 instructions (FP_SP_SPEC, "
    "scaled for counter sharing; monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "arm_fp_hp_spec": (
    "Grace host_cpu_hw: speculatively executed FP16 instructions (FP_HP_SPEC, "
    "scaled for counter sharing; monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "pmu_enabled_time": (
    "host_cpu_hw (Grace and x86) and the arm_aarch64_imc, "
    "intel_x86_uncore_imc_* and amd_x86_uncore_df_* rows: nanoseconds the "
    "hardware-counter events were enabled, summed over events (monitor 3.1)."
  ),
  "pmu_running_time": (
    "host_cpu_hw (Grace and x86) and the arm_aarch64_imc, "
    "intel_x86_uncore_imc_* and amd_x86_uncore_df_* rows: nanoseconds the "
    "hardware-counter events actually ran on a counter; below "
    "pmu_enabled_time the counts were scaled (monitor 3.1)."
  ),
  "pmu_solo_running_time": (
    "host_cpu_hw (Grace and x86): nanoseconds the core events would run if "
    "the monitor were the only counter user; pmu_running_time below it means "
    "another program held counters (monitor 3.1)."
  ),
  # x86 host_cpu_hw by direct perf (x86_core_perf.c, monitor 3.1 Phases 2+3).
  "fp_ops_retired": (
    "x86 host_cpu_hw: retired SSE/AVX floating-point operations of all "
    "precisions (FLOPs), scaled for counter sharing: AMD Zen3, Zen4 and Zen5, "
    "and Intel on monitors with cpu_counter_mode (the lane-weighted "
    "FP_ARITH sum); feeds avg_flops. Under cpu_counter_mode reduced a CPU "
    "reads PMU_CONTENDED (-13) while another program holds its counters."
  ),
  "amd_fp_dp_ops": (
    "AMD Zen5 host_cpu_hw: retired double-precision FLOPs (packed + scalar); "
    "single precision is fp_ops_retired minus this key (bf16 lands there). "
    "Other CPU classes store a sentinel; self-rotated with other events when "
    "the counters do not fit (archived rows: DISABLED (-12) under "
    "cpu_counter_mode reduced)."
  ),
  "fp_arith_inst_retired_scalar_double": (
    "Intel host_cpu_hw: retired scalar double-precision FP arithmetic "
    "instructions (1 FLOP each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced). Always 0 on "
    "Grace rows."
  ),
  "fp_arith_inst_retired_128b_packed_double": (
    "Intel host_cpu_hw: retired 128-bit packed double-precision FP arithmetic "
    "instructions (2 FLOPs each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "fp_arith_inst_retired_256b_packed_double": (
    "Intel host_cpu_hw: retired 256-bit packed double-precision FP arithmetic "
    "instructions (4 FLOPs each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "fp_arith_inst_retired_512b_packed_double": (
    "Intel host_cpu_hw: retired 512-bit packed double-precision FP arithmetic "
    "instructions (8 FLOPs each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "fp_arith_inst_retired_scalar_single": (
    "Intel host_cpu_hw: retired scalar single-precision FP arithmetic "
    "instructions (1 FLOP each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced). Always 0 on "
    "Grace rows."
  ),
  "fp_arith_inst_retired_128b_packed_single": (
    "Intel host_cpu_hw: retired 128-bit packed single-precision FP arithmetic "
    "instructions (4 FLOPs each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "fp_arith_inst_retired_256b_packed_single": (
    "Intel host_cpu_hw: retired 256-bit packed single-precision FP arithmetic "
    "instructions (8 FLOPs each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "fp_arith_inst_retired_512b_packed_single": (
    "Intel host_cpu_hw: retired 512-bit packed single-precision FP arithmetic "
    "instructions (16 FLOPs each; real counts since monitor 3.1); self-rotated with other events when the counters do not fit "
    "(archived rows: DISABLED (-12) under cpu_counter_mode reduced)."
  ),
  "mem_load_uops_retired_l1_hit": (
    "Intel host_cpu_hw (archived rows only; no longer emitted): retired loads "
    "that hit L1 on every Intel class since monitor 3.1; older ICX / SPR / "
    "EMR / GNR rows counted all loads, so do not compare across that upgrade."
  ),
  "mem_load_uops_retired_l2_hit": (
    "Intel host_cpu_hw (archived rows only; no longer emitted): retired loads "
    "that hit L2 (ICX and newer: filled since monitor 3.1)."
  ),
  "mem_load_uops_retired_llc_hit": (
    "Intel host_cpu_hw (archived rows only; no longer emitted): retired loads "
    "that hit the last-level cache (ICX and newer: filled since monitor 3.1)."
  ),
  # Intel IMC HBM CAS (x86_uncore_perf.c); DDR CAS remain dram_cas_*.
  "hbm_cas_reads": (
    "SPR / EMR HBM CAS read count (32 bytes each) on the hbm<N> rows of "
    "intel_x86_uncore_imc_spr / _emr, all sockets; paired with "
    "hbm_cas_writes for measured HBM BW."
  ),
  "hbm_cas_writes": (
    "SPR / EMR HBM CAS write count (32 bytes each) on the hbm<N> rows of "
    "intel_x86_uncore_imc_spr / _emr, all sockets; paired with "
    "hbm_cas_reads for measured HBM BW."
  ),
  # RAPL energy (x86_rapl.c): running mJ totals since begin, modulo 2^32.
  "pkg_energy": (
    "CPU package energy from intel_x86_rapl or amd_x86_rapl, a running total "
    "in mJ modulo 2^32 (its rate is watts); drives summary watts / amd_pkg_w "
    "and node power estimates."
  ),
  "core_energy": (
    "AMD amd_x86_rapl core energy, a running total in mJ modulo 2^32 (its "
    "rate is watts)."
  ),
  "pp0_energy": (
    "Intel intel_x86_rapl cores (PP0) energy, a running total in mJ modulo "
    "2^32 (its rate is watts)."
  ),
  "pp1_energy": (
    "Intel intel_x86_rapl PP1 (graphics, where present) energy, a running "
    "total in mJ modulo 2^32 (its rate is watts)."
  ),
  "dram_energy": (
    "Intel intel_x86_rapl DRAM energy, a running total in mJ modulo 2^32 "
    "(its rate is watts)."
  ),
  # AMD uncore (x86_uncore_perf.c): Rome / Milan one DF chan<N> row per DRAM
  # channel; Genoa / Turin one chan<N> row per amd_umc memory controller
  # PMU (the DF set only on kernels without amd_umc); older monitors
  # emitted one df row of dram_chanN_bytes, historical archives
  # MBW_CHANNEL_*.
  "dram_data_beats": (
    "AMD DF 64-byte DRAM data beats (reads and writes) on one DRAM channel (one chan<N> row per channel) from amd_x86_uncore_df_rome / amd_x86_uncore_df_milan."
  ),
  "dram_read_beats": (
    "AMD 64-byte DRAM read CAS commands on one memory controller from the amd_umc PMUs (one chan<N> row per memory controller) in amd_x86_uncore_df_genoa / amd_x86_uncore_df_turin."
  ),
  "dram_write_beats": (
    "AMD 64-byte DRAM write CAS commands on one memory controller from the amd_umc PMUs (one chan<N> row per memory controller) in amd_x86_uncore_df_genoa / amd_x86_uncore_df_turin."
  ),
  "dram_chan0_bytes": (
    "AMD DF DRAM channel 0 data beats (64 bytes each, despite the name) on the single df row of amd_x86_uncore_df_{rome,milan,genoa,turin} from older monitors; now one chan<N> row per channel with dram_data_beats or dram_read_beats / dram_write_beats."
  ),
  "dram_chan1_bytes": (
    "AMD DF DRAM channel 1 data beats (64 bytes each, despite the name) on the single df row of amd_x86_uncore_df_{rome,milan,genoa,turin} from older monitors; now one chan<N> row per channel with dram_data_beats or dram_read_beats / dram_write_beats."
  ),
  "dram_chan2_bytes": (
    "AMD DF DRAM channel 2 data beats (64 bytes each, despite the name) on the single df row of amd_x86_uncore_df_{rome,milan,genoa,turin} from older monitors; now one chan<N> row per channel with dram_data_beats or dram_read_beats / dram_write_beats."
  ),
  "dram_chan3_bytes": (
    "AMD DF DRAM channel 3 data beats (64 bytes each, despite the name) on the single df row of amd_x86_uncore_df_{rome,milan,genoa,turin} from older monitors; now one chan<N> row per channel with dram_data_beats or dram_read_beats / dram_write_beats."
  ),
  "MBW_CHANNEL_0": (
    "Historical AMD DF DRAM channel bandwidth counter (legacy archives; dual-read with dram_chan0_bytes)."
  ),
  "MBW_CHANNEL_1": (
    "Historical AMD DF DRAM channel bandwidth counter (legacy archives; dual-read with dram_chan1_bytes)."
  ),
  "MBW_CHANNEL_2": (
    "Historical AMD DF DRAM channel bandwidth counter (legacy archives; dual-read with dram_chan2_bytes)."
  ),
  "MBW_CHANNEL_3": (
    "Historical AMD DF DRAM channel bandwidth counter (legacy archives; dual-read with dram_chan3_bytes)."
  ),
  "MBW_CHANNEL_4": (
    "Historical AMD DF DRAM channel bandwidth counter for one DF DRAM channel (legacy 8-channel archives)."
  ),
  "MBW_CHANNEL_5": (
    "Historical AMD DF DRAM channel bandwidth counter for one DF DRAM channel (legacy 8-channel archives)."
  ),
  "MBW_CHANNEL_6": (
    "Historical AMD DF DRAM channel bandwidth counter for one DF DRAM channel (legacy 8-channel archives)."
  ),
  "MBW_CHANNEL_7": (
    "Historical AMD DF DRAM channel bandwidth counter for one DF DRAM channel (legacy 8-channel archives)."
  ),
  # Linux /proc/vmstat transparent hugepages (monitor vm.c).
  "thp_fault_alloc": "Linux /proc/vmstat: transparent hugepage allocations satisfied on fault.",
  "thp_fault_fallback": "Linux /proc/vmstat: THP fault handling fell back to small pages.",
  "thp_collapse_alloc": "Linux /proc/vmstat: successful collapse of page tables into a THP.",
  "thp_collapse_alloc_failed": "Linux /proc/vmstat: failed attempts to collapse mappings into a THP.",
  "thp_split": "Linux /proc/vmstat: transparent hugepage splits (e.g. unmap, compaction, or policy).",
}


def generic(k: str) -> str:
  """
  Build a generic metadata entry.

  Args:
    k (str): String for k.

  Returns:
    str: str produced by this call.

  Examples:
    >>> generic("x")  # doctest: +SKIP
  """
  if re.fullmatch(r"CTL\d+", k):
    return "Performance event select register (programs the paired general-purpose counter)."
  if re.fullmatch(r"CTR\d+", k):
    return "General-purpose performance-monitoring counter value; meaning depends on paired CTL programming."
  if re.match(r"V[13]_CTL\d+", k) or re.match(r"V[13]_CTR\d+", k):
    return "Intel uncore / mesh CHA counter or control register (Skylake-class naming)."
  if k.startswith("MBW_CHANNEL_"):
    return (
      "Historical AMD DF DRAM channel bandwidth counter "
      "(legacy archives; dual-read with dram_chan*_bytes when present)."
    )
  if k.startswith(("mds_", "ost_", "ldlm_")):
    return "Lustre client metadata (MDC) or OSC statistic from /proc/fs/lustre."
  if k.startswith("pg") or k in (
    "pswpin",
    "pswpout",
    "allocstall",
    "pageoutrun",
    "slabs_scanned",
    "kswapd_steal",
    "kswapd_inodesteal",
    "nr_anon_transparent_hugepages",
  ):
    return "Kernel VM statistic from /proc/vmstat (Linux kernel documentation)."
  if k in (
    "MemTotal",
    "MemFree",
    "MemUsed",
    "Active",
    "Inactive",
    "Dirty",
    "Writeback",
    "Slab",
    "Mapped",
    "AnonPages",
    "PageTables",
    "HugePages_Total",
    "HugePages_Free",
    "AnonHugePages",
    "NFS_Unstable",
    "Bounce",
    "FilePages",
  ):
    return "NUMA-node memory field from /sys/devices/system/node/nodeN/meminfo (kilobytes unless noted)."
  if k.startswith("port_") or (k.startswith("Port") and k not in DESC):
    return "Network or fabric port performance counter (InfiniBand sysfs, extended MAD, or Omni-Path)."
  return "Telemetry field published by the HPCPerfStats monitor as host_data.event (see monitor/src for the owning stats type)."


def main() -> int:
  """
  Run this module's command-line entrypoint.

  Returns:
    int: int produced by this call.

  Examples:
    >>> main()  # doctest: +SKIP
  """
  if not MONITOR_SRC.is_dir():
    print("monitor/src not found at", MONITOR_SRC, file=sys.stderr)
    return 1
  names = {n for n in collect_all_names() if n not in RETIRED_EVENT_NAMES}
  names |= HISTORICAL_EVENT_NAMES | EXTRA_EVENT_NAMES
  lines = [
    "/**",
    " * Monitor `host_data.event` names: definitions align with HPCPerfStats/monitor schema KEYS.",
    " * Regenerate: python3 hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py",
    " * (see .claude/rules/variable-metadata-monitor-contract.md).",
    " */",
    "",
    "export const MONITOR_EVENT_METADATA = {",
  ]
  for k in sorted(names):
    d = (DESC.get(k) or generic(k)).replace("\\", "\\\\").replace('"', '\\"')
    lines.append(f'  {k}: {{ description: "{d}" }},')
  lines.append("};")
  lines.append("")
  OUT.write_text("\n".join(lines), encoding="utf-8")
  print("Wrote", OUT, "keys=", len(names))
  return 0


if __name__ == "__main__":
  raise SystemExit(main())

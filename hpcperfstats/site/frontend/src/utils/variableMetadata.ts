/**
 * Tooltip copy keyed by metric / event short name (before units in brackets).
 *
 * VARIABLE_METADATA spreads legacy monitor events, then current monitor events, then the
 * UI tables in this file; later entries win so UI wording overrides generic monitor text.
 *
 * Optional `researcherUse` (aligned with docs/reference/web-ui-metrics.md) is
 * shown below the definition in the job-detail help tooltip.
 */

import { MONITOR_EVENT_METADATA } from "./variableMetadataMonitorEvents";
import { MONITOR_EVENT_METADATA_LEGACY } from "./variableMetadataMonitorEventsLegacy";

const JOB_ACCOUNTING_AND_DERIVED_METADATA = {
  // Job accounting fields (job_data model).
  jid: {
    description: "Slurm job ID (unique identifier for the job).",
    researcherUse: "Cross-reference logs, support tickets, and reproducer scripts.",
  },
  username: {
    description: "Username of the job owner from Slurm accounting.",
    researcherUse: "Ownership and fair-share context.",
  },
  host: {
    description: "Compute node hostname recorded in the job allocation host list.",
    researcherUse:
      "Find jobs that ran on a specific node when investigating node-local failures or performance anomalies.",
  },
  account: {
    description: "Project/account charged for the job in Slurm accounting.",
    researcherUse: "Billing and policy: which allocation was charged.",
  },
  start_time: {
    description: "Timestamp when the job started running.",
    researcherUse: "Align with external logs; detect an unexpected early end.",
  },
  end_time: {
    description: "Timestamp when the job finished running.",
    researcherUse: "Align with external logs; detect an unexpected early end.",
  },
  runtime: {
    description: "Elapsed runtime of the job in seconds.",
    researcherUse:
      "Compare to requested time: jobs that always use much less than requested may be over-requesting; jobs near the limit may be timing out.",
  },
  timelimit: {
    description: "Requested walltime limit for the job in seconds.",
    researcherUse: "Risk of preemption or timeout if runtime approaches this value.",
  },
  queue: {
    description: "Queue/partition the job ran in.",
    researcherUse: "Explains hardware policy (GPU versus CPU, debug versus production).",
  },
  jobname: {
    description: "Job name as submitted to the scheduler.",
    researcherUse: "Often encodes an experiment id or binary name for a quick sanity check.",
  },
  state: {
    description: "Final scheduler state for the job (e.g., COMPLETED, FAILED).",
    researcherUse: "Failed jobs may still have partial telemetry—still worth opening the job page.",
  },
  ncores: {
    description: "Number of CPU cores allocated to the job.",
    researcherUse: "Match to how you launched MPI or OpenMP; miscounts can mean wrong binding.",
  },
  nhosts: {
    description: "Number of nodes allocated to the job.",
    researcherUse:
      "Multi-node imbalance metrics and network plots only make sense in this node-count context.",
  },
  node_hrs: {
    description: "Allocated node-hours for the job: node count multiplied by elapsed runtime in hours.",
    researcherUse:
      "Estimate allocation cost and compare resource scale across jobs with different runtimes or node counts.",
  },
  metrics_distinct_time_count: {
    description:
      "Sum over job hosts of distinct sample timestamps in host_data for this job’s time window, as recorded when job-level metrics were last persisted. This is not the raw row count of host_data.",
    researcherUse: "Operators use sample count to diagnose sparse or broken sampling.",
  },
  staff_artifact_contract: {
    description:
      "Staff-only diagnostic: current plot and detail artifact schema versions compiled into this deployment, plus the distinct non-null artifact_schema values stored on this job’s job_plot_artifact and job_detail_artifact rows. Fingerprints still decide cache hits; schema ints are for operators comparing code vs DB after a bump. DB lists distinct non-null artifact_schema values only. Empty/none does not mean plots are missing — Valkey, legacy NULL-schema rows, or prewarmed artifacts may still serve payloads.",
    researcherUse:
      "When current and DB differ, plots or detail payloads may still be stale until prewarm recomputes them; empty DB lists mean no non-null schema columns (Valkey or legacy null-schema rows may still serve payloads).",
  },

  // Job-level derived metrics (hpcperfstats/analysis/metrics/lib/metrics.py catalog).
  avg_blockbw: {
    description:
      "Average block-device throughput computed from read and write sectors over the job (GB/s).",
    researcherUse:
      "Local scratch spill, local checkpoint, or unexpected disk traffic versus shared filesystem work.",
  },
  avg_cpuusage: {
    description:
      "Job-total busy CPU cores: sum across hosts of each host's mean busy-core count from user/system/nice (not a mean-of-hosts). Compare with the job's allocated core count (ncores). Older rows computed before this change may still be mean-per-host until metrics are recomputed.",
    researcherUse:
      "Persistently below allocated cores can mean synchronization, I/O wait, or OpenMP/MPI under-subscription; pairs with CPU-bound failure checks.",
  },
  avg_sharedfs_iops: {
    description:
      "Average metadata and I/O operation rate summing Lustre llite, NFS READ/WRITE, and BeeGFS vfs_*_ops counters over the job when present. An Insufficient Data reason on this metric means the job failed the telemetry coverage gate, not that shared-filesystem counters were absent.",
    researcherUse:
      "Metadata-heavy jobs: small files, directory creation storms, or recursive listing in batch scripts.",
  },
  avg_sharedfs_bw: {
    description:
      "Average read+write bandwidth summing Lustre llite, NFS, and BeeGFS byte counters over the job when present. An Insufficient Data reason on this metric means the job failed the telemetry coverage gate, not that FSIO totals were missing.",
    researcherUse:
      "Checkpoint and post-processing I/O; compare with Lustre/NFS/BeeGFS summary subplots for time structure.",
  },
  avg_ibbw: {
    description:
      "Average high-speed fabric bandwidth from InfiniBand extended counters, else Omni-Path, else summed Ethernet bytes (MB/s).",
    researcherUse:
      "Fabric usage and message-size hints; high fabric with low CPU FLOPs can suggest network-bound MPI or collectives.",
  },
  avg_fabric_mb_per_gflops: {
    description:
      "Ratio of average fabric bandwidth (MB/s) to average floating-point throughput (GFLOP/s), using the same job-mean fabric and FLOP paths as avg_ibbw and avg_flops.",
    researcherUse:
      "Weak scaling and MPI+GPU studies where communication intensity should rise with scale.",
  },
  avg_tensor_active: {
    description:
      "Average DCGM tensor-pipe activity percentage (NVIDIA preferred; AMD GPU when the same field is populated). Prefer avg_tensor_imma/hmma/dmma_active when those splits are present; the GPU Multiprecision Mix shows the part of this no split explains as Tensor (unattributed).",
    researcherUse:
      "See whether time sits in tensor-heavy paths when changing precision or framework version.",
  },
  avg_tensor_imma_active: {
    description:
      "Average DCGM tensor IMMA pipe activity percentage (INT8/INT4 tensor path).",
    researcherUse:
      "Compare with HMMA/DFMA splits to see which tensor pipe dominates mixed-precision kernels.",
  },
  avg_tensor_hmma_active: {
    description:
      "Average tensor HMMA pipe busy percentage; one counter for FP16, BF16, TF32 and FP8 tensor math, so it does not say which of those precisions ran.",
    researcherUse:
      "Useful when validating reduced-precision tensor-core usage versus scalar FP pipes; tensor FLOPs derived from it are estimates.",
  },
  avg_tensor_dmma_active: {
    description:
      "Average tensor DMMA (FP64 matrix) pipe busy percentage; measured on Hopper and Blackwell, counter not present on A100.",
    researcherUse:
      "High DMMA shows FP64 work running on tensor cores (for example DGEMM in cuBLAS or cuSOLVER).",
  },
  avg_tensor_dfma_active: {
    description:
      "Average FP64 FMA pipe busy percentage (DCGM DFMA). On Hopper and Blackwell it equals avg_fp64_active, so it is not a tensor pipe and is not a GPU Multiprecision Mix wedge.",
    researcherUse:
      "Read avg_fp64_active and avg_tensor_dmma_active for FP64 work; this row stays so older reports remain comparable.",
  },
  avg_integer_active: {
    description:
      "Average GPU integer pipe busy percentage (NVIDIA). On Hopper it is busy, about half the time, under FP work too (address and index math); on Blackwell it stays near 0; absent on A100.",
    researcherUse:
      "Integer-heavy kernels (hashing, sorting, graph codes) show here; on Hopper do not read a busy integer pipe as a lack of FP work.",
  },
  avg_compute_engine_util: {
    description:
      "Average Intel Data Center GPU Max (PVC) compute engine busy percentage from XPU Manager (compute engine group utilization, max over tiles). Intel PVC jobs that ran on GPU firmware older than PVC2_1.23423 may show incorrect values.",
    researcherUse:
      "Low values on a PVC job mean the GPU tiles sat idle (host-side work, data movement, or too little work per launch); near 100 means the compute engines stayed busy.",
  },
  avg_fp16_active: {
    description:
      "Average GPU FP16 pipeline activity percentage (NVIDIA preferred; AMD GPU when the same field is populated).",
    researcherUse:
      "Quantifies lower-precision execution share for mixed-precision training and inference runs.",
  },
  avg_fp32_active: {
    description:
      "Average GPU FP32 pipeline activity percentage (NVIDIA preferred; AMD GPU when the same field is populated).",
    researcherUse:
      "Highlights single-precision dominated phases when comparing precision policies.",
  },
  avg_fp64_active: {
    description:
      "Average GPU FP64 pipeline activity percentage (NVIDIA preferred; AMD GPU when the same field is populated).",
    researcherUse:
      "Shows double-precision intensity for numerically sensitive kernels on GPUs.",
  },
  avg_gpu_mem_bw_gbps: {
    description:
      "Average estimated GPU HBM/memory bandwidth rate from DCGM (GB/s), job-mean across hosts and time buckets.",
    researcherUse:
      "Memory-bound versus compute-bound layers in deep networks when HBM counters exist.",
  },
  avg_fabric_mb_per_avg_tensor: {
    description:
      "Heuristic ratio: average fabric MB/s divided by average tensor-activity percent (scaled to a fractional duty cycle), for coupled MPI plus GPU workloads.",
    researcherUse:
      "Communication intensity relative to tensor activity for heterogeneous MPI+GPU workflows.",
  },
  avg_flops: {
    description:
      "Average floating-point throughput (GFLOP/s) from the AMD retired FLOPs counter (fp_ops_retired), Intel FP_ARITH (instructions times vector lanes) or legacy SSE proxies, or Grace measured FLOPs (arm_est_flops).",
    researcherUse:
      "Computational intensity over time; pair with fabric bytes and CPU roofline for bottleneck stories.",
  },
  avg_flops64b: {
    description:
      "Average double-precision floating-point throughput (GFLOP/s) from Intel FP_ARITH double events (instructions times vector lanes) or AMD Zen5 double-precision FLOPs (same basis as summary flops64b).",
    researcherUse:
      "FP64 FLOP rate on Intel and AMD Zen5 hosts; the CPU Multiprecision Mix pie uses avg_fp64_instr instead.",
  },
  avg_flops32b: {
    description:
      "Average single-precision floating-point throughput (GFLOP/s) from Intel FP_ARITH single events (instructions times vector lanes) or AMD Zen5 FLOPs minus double-precision FLOPs (same basis as summary flops32b).",
    researcherUse:
      "FP32 FLOP rate on Intel and AMD Zen5 hosts; the CPU Multiprecision Mix pie uses avg_fp32_instr instead.",
  },
  avg_fp64_instr: {
    description:
      "Average CPU FP64 rate from host_cpu_hw: Grace arm_fp_dp_spec (FP_DP_SPEC speculative count) or Intel retired FP_ARITH double instructions, in Ginstr/s, which count instructions, not FLOPs (a vector instruction counts once); on AMD Zen5 it is double-precision GFLOP/s (amd_fp_dp_ops), the only split that CPU exposes.",
    researcherUse:
      "FP64 wedge of the CPU Multiprecision Mix; a DGEMM-like code is FP64-dominant.",
  },
  avg_fp32_instr: {
    description:
      "Average CPU FP32 rate from host_cpu_hw: Grace arm_fp_sp_spec (FP_SP_SPEC speculative count) or Intel retired FP_ARITH single instructions, in Ginstr/s, which count instructions, not FLOPs (a vector instruction counts once); on AMD Zen5 it is single-precision GFLOP/s (fp_ops_retired minus amd_fp_dp_ops, bf16 included), the only split that CPU exposes.",
    researcherUse:
      "FP32 wedge of the CPU Multiprecision Mix; compare with FP64 when testing reduced precision.",
  },
  avg_fp16_instr: {
    description:
      "Average CPU FP16 instruction rate (Ginstr/s) from host_cpu_hw arm_fp_hp_spec (Grace FP_HP_SPEC speculative count). Counts instructions, not FLOPs: a vector instruction counts once.",
    researcherUse:
      "FP16 wedge of the CPU Multiprecision Mix; shows half-precision work such as CPU-side ML inference.",
  },
  avg_arm_int8_ops: {
    description:
      "Average CPU INT8 SVE instruction rate (Ginstr/s) from host_cpu_hw arm_int8_ops (ASE_SVE_INT8_SPEC). Not included in arm_est_flops / avg_flops.",
    researcherUse:
      "INT8 wedge of the CPU Multiprecision Mix; compare with the FP64/FP32/FP16 instruction shares.",
  },
  avg_arm_int16_ops: {
    description:
      "Average CPU INT16 SVE instruction rate (Ginstr/s) from host_cpu_hw arm_int16_ops (ASE_SVE_INT16_SPEC). Not included in arm_est_flops / avg_flops.",
    researcherUse:
      "INT16 wedge of the CPU Multiprecision Mix; compare with the FP64/FP32/FP16 instruction shares.",
  },
  avg_pmu_running_pct: {
    description:
      "Share of enabled time the CPU hardware-counter events actually ran on a counter (%), from host_cpu_hw pmu_running_time / pmu_enabled_time (Grace, monitor 3.1 Phase 1b builds). Below 100% the counts are scaled estimates; on a quiet Grace node the monitor alone runs about 75% (measured 75.3%; the ideal is 77.8%) because it uses more events than the core has counters.",
    researcherUse:
      "How directly the CPU counters were measured; read it with avg_pmu_outside_pct, which separates other programs from the monitor's own sharing.",
  },
  avg_pmu_outside_pct: {
    description:
      "Share of the expected counter time that other programs took (%), 1 - pmu_running_time / pmu_solo_running_time on host_cpu_hw (Grace, monitor 3.1 Phase 1b builds). A quiet node reads about 3% (kernel counter rotation, measured 3.2% on Vista); Horizon GB200 nodes read about 74% because nvidia-powerd holds counters (measured 73.6%).",
    researcherUse:
      "Explains node-to-node differences in counter coverage: a steady high value on every job of a node type comes from a node service (Horizon GB200 nodes run a GPU power service, about 74%), while a value clearly above other jobs on the same node type points at a tool in your job, such as a profiler.",
  },
  avg_mbw: {
    description:
      "Average DRAM memory bandwidth (GB/s) from AMD Data Fabric channels, Intel IMC CAS counters, ARM IMC, or synthetic ARM/DCGM bytes.",
    researcherUse:
      "High DRAM bandwidth with CPU roofline near the memory roof points to bandwidth-limited CPU kernels.",
  },

  avg_freq: {
    description:
      "Average effective CPU frequency (GHz) from APERF/MPERF or equivalent PMC ratios over the job.",
    researcherUse:
      "Frequency versus power and thermal policy; compare with package power traces on the summary plot.",
  },
  avg_ethbw: {
    description:
      "Average Ethernet bandwidth computed from per-interface receive+transmit byte counters over the job (MB/s).",
    researcherUse:
      "TCP/IP-heavy paths: object storage, HTTP, or distributed deep learning without RoCE.",
  },
  detail_gpu_active: {
    description:
      "Count of GPUs whose peak utilization in the job window is above zero, using the same vendor and event as GPU utilization.",
    researcherUse:
      "Quick read on how many devices showed non-idle utilization during the job.",
  },
  detail_gpu_util_max: {
    description:
      "Sum of per-device peak GPU utilization (%) in the job window (same aggregate as job detail).",
    researcherUse:
      "Upper-bound style signal when comparing against device counts; not an average across devices.",
  },
  detail_gpu_util_mean: {
    description:
      "Sum of per-device average GPU utilization (%) in the job window (same aggregate as job detail). Displayed as value out of gpu_count×100 when GPU count is known.",
    researcherUse:
      "Matches the job-detail GPU mean % and the catalog metric GPU % (avg_gpuutil). Compare against gpu_count×100 for capacity context.",
  },
  detail_gpu_count: {
    description:
      "GPUs per host from the job's GPU affinity list, else the larger of the gpu_count sample and the GPUs with utilization rows, for the vendor whose rows feed GPU utilization (NVIDIA, AMD or Intel), summed over hosts.",
    researcherUse:
      "Hardware capacity context for utilization and activity counts.",
  },
  detail_fsio_llite_read_mb: {
    description:
      "Total Lustre llite vfs_read_bytes delta over the job window (MB), for job-detail FSIO (same path as live host_data when metrics are missing).",
    researcherUse:
      "Parallel file read volume on Lustre when llite telemetry is present.",
  },
  detail_fsio_llite_write_mb: {
    description:
      "Total Lustre llite vfs_write_bytes delta over the job window (MB), for job-detail FSIO.",
    researcherUse:
      "Parallel file write volume on Lustre when llite telemetry is present.",
  },
  detail_fsio_nfs_read_mb: {
    description:
      "Total NFS client read byte deltas (aggregated counter families) over the job window (MB), used when Lustre llite is absent.",
    researcherUse:
      "NFS-heavy workflows when Lustre llite is not available.",
  },
  detail_fsio_nfs_write_mb: {
    description:
      "Total NFS client write byte deltas over the job window (MB), used when Lustre llite is absent.",
    researcherUse:
      "NFS-heavy workflows when Lustre llite is not available.",
  },
  detail_fsio_llite_peak_mb_s: {
    description:
      "Peak aggregate Lustre client MB/s over the job: maximum over sample times of (read MB/s + write MB/s), each summed across hosts, using the same llite byte counters as the summary plot.",
    researcherUse:
      "Short burst read/write load on Lustre versus long-window totals.",
  },
  detail_fsio_llite_peak_iops: {
    description:
      "Peak aggregate Lustre client metadata IOPS: maximum over sample times of summed llite arc rates for the same metadata event set as the summary liops panel.",
    researcherUse:
      "Burst metadata load (creates, stats, readdirs) versus steady streaming.",
  },
  detail_fsio_nfs_peak_mb_s: {
    description:
      "Peak aggregate NFS client MB/s over the job: maximum over sample times of summed read and write MB/s (same counter families as summary NFS read/write panels).",
    researcherUse:
      "Short NFS throughput bursts when Lustre llite is absent.",
  },
  detail_fsio_nfs_peak_iops: {
    description:
      "Peak aggregate NFS client IOPS: maximum over sample times of summed READ_ops and WRITE_ops arc rates.",
    researcherUse:
      "Burst small-file or metadata-heavy NFS phases.",
  },
  detail_fsio_beegfs_read_mb: {
    description:
      "Total BeeGFS client vfs_read_bytes delta over the job window (MB), for job-detail FSIO.",
    researcherUse:
      "Parallel file read volume on BeeGFS when beegfs_client telemetry is present.",
  },
  detail_fsio_beegfs_write_mb: {
    description:
      "Total BeeGFS client vfs_write_bytes delta over the job window (MB), for job-detail FSIO.",
    researcherUse:
      "Parallel file write volume on BeeGFS when beegfs_client telemetry is present.",
  },
  detail_fsio_beegfs_peak_mb_s: {
    description:
      "Peak aggregate BeeGFS client MB/s over the job: maximum over sample times of (read MB/s + write MB/s), each summed across hosts, using the same BeeGFS byte counters as the summary plot.",
    researcherUse:
      "Short burst read/write load on BeeGFS versus long-window totals.",
  },
  detail_fsio_beegfs_peak_iops: {
    description:
      "Peak aggregate BeeGFS client metadata IOPS: maximum over sample times of summed beegfs_client arc rates for the same metadata event set as the summary beegfs_iops panel.",
    researcherUse:
      "Burst metadata load (creates, stats, readdirs) versus steady streaming on BeeGFS.",
  },
  avg_gpuutil: {
    description:
      "Each GPU's mean utilization over the job window, summed over the job's GPUs (first vendor with utilization rows: NVIDIA, then AMD, then Intel; gpu_util, else utilization); same value as the detail GPU mean, up to GPU count x 100.",
    researcherUse:
      "Distinguish idle GPUs (launcher bugs, CPU preprocessing bottleneck) from sustained accelerator work; aligned with job-detail GPU mean.",
  },
  avg_packetsize: {
    description:
      "Mean fabric packet payload size: total transmitted+received bytes divided by transmitted+received packets over the job.",
    researcherUse:
      "Many small messages versus bulk transfers when diagnosing MPI and fabric behavior.",
  },
  max_fabricbw: {
    description:
      "Peak fabric data rate (MB/s) from the largest interval rate of transmitted+received fabric bytes, using the same MiB and Omni-Path flit conversions as avg_ibbw (host_ib / host_opa / Ethernet).",
    researcherUse:
      "Peak interconnect load for network-bound or collective-heavy phases; should be on the same scale as avg_ibbw, not packet-rate magnitude.",
  },
  max_lnetbw: {
    description:
      "Peak Lustre LNET client data rate (MB/s) from transmitted+received LNET byte counters.",
    researcherUse:
      "Read-heavy versus write-heavy parallel I/O on the Lustre client path.",
  },
  max_mds: {
    description:
      "Peak shared-filesystem metadata or client operation rate (Lustre llite ops, NFS ops, and/or BeeGFS vfs_*_ops), in operations per second.",
    researcherUse:
      "Metadata storms alongside I/O-bound diagnosis (file-per-rank, small writes, directory-heavy scripts).",
  },
  max_packetrate: {
    description:
      "Peak fabric packet rate (packets/s) from transmitted+received packet counters.",
    researcherUse:
      "Complements average packet size for many-small-message versus bulk-transfer stories.",
  },
  max_opa_congestion_rate: {
    description:
      "Peak combined rate of Omni-Path congestion-related port counters (wait, switch congestion, FECN/BECN) over the job.",
    researcherUse:
      "Network quality versus pure byte volume on Omni-Path; pair with wait and ECN summary traces.",
  },
  max_numa_remote_rate: {
    description:
      "Peak combined rate of NUMA counters indicating non-local memory access (miss, foreign, other_node) over the job.",
    researcherUse:
      "High remote traffic suggests numactl, first-touch, or MPI rank placement fixes.",
  },
  max_gpu_power: {
    description:
      "Maximum sampled GPU power draw (watts) over the job across all GPUs and hosts.",
    researcherUse:
      "Power headroom and cooling stress on accelerators.",
  },
  max_node_power_est_w: {
    description:
      "Peak estimated on-node power (watts) from telemetry: Intel/AMD RAPL or Grace per-socket power summed over sockets, plus GPU draw, or module power alone when a module meter reads above zero—not BMC or PDU.",
    researcherUse:
      "Energy-to-solution comparisons across algorithms when estimates are meaningful.",
  },
  avg_node_power_est_w: {
    description:
      "Mean estimated on-node power (watts) over samples where the estimate is defined (same construction as max_node_power_est_w).",
    researcherUse:
      "Average node power for energy-to-solution comparisons.",
  },
  job_cpu_gpu_watt_hours: {
    description:
      "Estimated on-node energy for the job in watt-hours: integrate node_power_est_w over time per host (trapezoid), then sum hosts. Requires usable CPU power fragments; GPU power is included when present. Not module-only without a CPU side.",
    researcherUse:
      "Total on-node energy for comparing jobs or estimating cost when BMC/PDU meters are unavailable. On Job Detail, the Resources title omits +GPU when the job has no GPUs.",
  },
  max_gpu_link_gbps: {
    description:
      "Peak PCIe plus NVLink byte rate (GB/s) from DCGM PROF link counters (NVIDIA nvidia_gpu type).",
    researcherUse:
      "Staging, device-to-device traffic, and collectives using GPU-direct paths; link saturation versus compute.",
  },
  max_gpu_clock_event_reasons: {
    description:
      "Peak DCGM GPU clock event reasons bitmask over the job. On Job Detail the Metrics cell shows the named throttle flags (for example SW power cap, HW thermal slowdown) instead of the raw integer; Extended Search and the API still use the numeric value.",
    researcherUse:
      "Named flags identify why clocks were limited (power cap, thermal, sync boost, idle). Correlate with GPU power/temperature traces and workload bursts; nonzero search filters still use the numeric bitmask.",
  },
  cpu_gflop_per_wh: {
    description:
      "CPU floating-point work per unit of CPU energy: the job's mean CPU FLOP rate per node times the node-time the CPU power was sampled, divided by the CPU share of the estimated node energy (RAPL or socket power, not GPU power). Not stored for jobs on nodes that report one combined CPU+GPU module power (GH200) or with less than 1 Wh of CPU energy.",
    researcherUse:
      "Compare the energy efficiency of CPU code versions or input sizes; a drop at the same FLOP rate means more power for the same work (higher clocks, idle cores still drawing power).",
  },
  gpu_gflop_per_wh: {
    description:
      "Estimated GPU floating-point work per unit of GPU energy: the monitor's estimated GPU FLOP count (from pipe duty cycles, not a measured FP64 count) divided by the GPU share of the estimated node energy. Not stored for combined CPU+GPU module power nodes (GH200) or below 1 Wh of GPU energy.",
    researcherUse:
      "Compare the energy efficiency of GPU runs, for example precision or batch-size choices; treat it as an estimate and compare like with like on one GPU model.",
  },
  node_gflop_per_wh: {
    description:
      "CPU plus estimated GPU floating-point work per unit of node energy: the job's mean CPU FLOP rate per node times the node-time sampled, plus the monitor's estimated GPU FLOP count, divided by the job's estimated node energy (the watt-hours of the node power estimate, including combined CPU+GPU module power on GH200). Not stored below 1 Wh of node energy or when neither a CPU nor a GPU FLOP rate was measured.",
    researcherUse:
      "One energy-efficiency number for the whole node, also on GH200 nodes where CPU and GPU energy cannot be split; compare runs on the same node type, and remember the GPU part is an estimate.",
  },
  cpu_energy_wh: {
    description:
      "CPU energy of the job in watt-hours: the CPU share of the node power estimate (socket or RAPL package power, not GPU power) integrated over time per host, then summed over hosts. It is the energy CPU GFLOP per Wh divides by. Not stored for jobs on nodes that report one combined CPU+GPU module power (GH200); a measured 0 is a value.",
    researcherUse:
      "How much of the job's energy the CPUs drew; compare it with the GPU energy to see which device dominates the job's energy, and with job_cpu_gpu_watt_hours for the whole node.",
  },
  gpu_energy_wh: {
    description:
      "GPU energy of the job in watt-hours: the NVIDIA GPU power of the job's GPUs integrated over time per host, then summed over hosts. It is the energy GPU GFLOP per Wh divides by. Not stored for jobs on nodes that report one combined CPU+GPU module power (GH200); a measured 0 is a value.",
    researcherUse:
      "How much of the job's energy the GPUs drew; a large GPU energy with low GPU utilization points to GPUs held but mostly idle, which is worth trimming from the allocation.",
  },
  gpu_clock_reasons_or: {
    description:
      "Every DCGM GPU clock event reason seen on any of the job's NVIDIA GPUs during the job (bitwise OR of all samples), without the GPU idle flag. 0 means the clocks were never limited. On Job Detail the Metrics cell shows the named flags instead of the raw integer; Extended Search and the API use the numeric value.",
    researcherUse:
      "Shows whether power caps, thermal slowdown or a power brake ever limited the GPUs; use the per-flag share metrics to see for how long.",
  },
  gpu_thr_sw_power_cap_pct: {
    description:
      "Percent of the job's NVIDIA GPU samples whose clocks were limited by the software power cap (DCGM flag SW power cap).",
    researcherUse:
      "A high share means the GPUs ran at their power limit; a lower power or precision workload may run at the same speed for less energy.",
  },
  gpu_thr_hw_slowdown_pct: {
    description:
      "Percent of the job's NVIDIA GPU samples in hardware slowdown (DCGM flag HW slowdown: temperature, power or P-state).",
    researcherUse:
      "Sustained hardware slowdown points to a node cooling or power delivery problem; report it to the site staff with the job ID.",
  },
  gpu_thr_sw_thermal_pct: {
    description:
      "Percent of the job's NVIDIA GPU samples in software thermal slowdown (DCGM flag SW thermal slowdown).",
    researcherUse:
      "GPUs running hot enough for the driver to lower clocks; compare across nodes to find a poorly cooled node.",
  },
  gpu_thr_hw_thermal_pct: {
    description:
      "Percent of the job's NVIDIA GPU samples in hardware thermal slowdown (DCGM flag HW thermal slowdown).",
    researcherUse:
      "Hardware thermal protection reduced clocks; performance varies with node temperature, so report repeated cases to site staff.",
  },
  gpu_thr_hw_power_brake_pct: {
    description:
      "Percent of the job's NVIDIA GPU samples under the hardware power brake (DCGM flag HW power brake, asserted by the system power supply).",
    researcherUse:
      "The node or rack power supply limited the GPUs; slowdowns here are not caused by your code.",
  },
  gpu_pcie_replays: {
    description:
      "Total PCIe link-level packet replays (retransmissions after link errors) on the job's NVIDIA GPUs during the job.",
    researcherUse:
      "A nonzero count points to a degraded PCIe link that can slow host-device transfers; report repeated replays on one node to site staff.",
  },
  cpu_flop_peak_pct: {
    description:
      "The job's mean CPU FLOP rate per node as a percent of the node's theoretical FP64 peak FLOP rate reported by the monitor (all logical CPUs at base clock). The FLOP rate counts all precisions, as the CPU roofline does.",
    researcherUse:
      "How close the code gets to the node's compute peak; low values on a compute-bound code suggest missing vectorization or poor core usage.",
  },
  mem_hwm: {
    description:
      "Peak resident set size (high water mark) of sampled compute processes during the job, from /proc status fields (GiB when scaled in metrics).",
    researcherUse:
      "Compare to per-node RAM for host OOM risk on larger inputs; pairs with scheduler OOM signals.",
  },
  node_imbalance: {
    description:
      "CPU utilization imbalance across nodes: maximum relative shortfall of per-node mean CPU busy time versus the busiest node.",
    researcherUse:
      "Classic load imbalance or a root process doing extra work; pair with per-node CPU and instruction metrics for stragglers.",
  },
  time_imbalance: {
    description:
      "CPU time imbalance percentage: minimum ratio of average CPU rate after versus before a sliding time slice over the job.",
    researcherUse:
      "Phases or shrinking parallelism within the job window versus steady CPU use.",
  },
  flops_node_imbalance: {
    description:
      "Maximum across nodes of mean relative shortfall in FLOP rate versus the fastest node (same construction as CPU node imbalance).",
    researcherUse:
      "Compute imbalance across nodes when FLOP counters exist, beyond utilization alone.",
  },
  fabric_node_imbalance: {
    description:
      "Maximum across nodes of mean relative shortfall in fabric byte rate versus the busiest node (InfiniBand preferred, else Omni-Path).",
    researcherUse:
      "MPI traffic unevenly distributed across nodes; rank-to-node mapping or I/O-rank effects.",
  },
  dram_bw_node_imbalance: {
    description:
      "DRAM bandwidth imbalance across nodes from AMD DF memory channels or Intel IMC CAS counters (relative shortfall versus fastest node).",
    researcherUse:
      "Different subdomain sizes, imbalanced decomposition, or one rank dominating memory bandwidth.",
  },
  lnet_node_imbalance: {
    description:
      "Lustre LNET client byte-rate imbalance across nodes (transmit plus receive counter rates).",
    researcherUse:
      "Parallel I/O imbalance on the Lustre client path.",
  },
  gpu_util_node_imbalance: {
    description:
      "GPU utilization imbalance across nodes from per-sample utilization versus the max-util GPU at each timestamp.",
    researcherUse:
      "Multi-node training: straggler GPUs or uneven batch distribution.",
  },
  tensor_node_imbalance: {
    description:
      "Tensor-pipe activity imbalance across nodes (same construction as GPU util imbalance on tensor_active).",
    researcherUse:
      "Cross-node evenness of tensor-pipeline activity for AI workloads.",
  },
  vecpercent_64b: {
    description:
      "Fraction of double-precision FLOPs delivered via vector instructions (vs scalar), from performance counters.",
    researcherUse:
      "Low vector share on FP-heavy loops points to compiler flags, data layout, or mixed precision not using wide vectors.",
  },
  vecpercent_32b: {
    description:
      "Fraction of single-precision FLOPs delivered via vector instructions (vs scalar), from performance counters.",
    researcherUse:
      "Low vector share on FP-heavy loops points to compiler flags, data layout, or mixed precision not using wide vectors.",
  },
  avg_vector_width_64b: {
    description:
      "Effective vector width for double-precision arithmetic inferred from FP_ARITH or legacy SSE counters.",
    researcherUse:
      "SIMD width mix for reasoning about vectorization versus scalar-heavy regions.",
  },
  avg_vector_width_32b: {
    description:
      "Effective vector width for single-precision arithmetic inferred from FP_ARITH or legacy SSE counters.",
    researcherUse:
      "SIMD width mix for reasoning about vectorization versus scalar-heavy regions.",
  },

  // Legacy metric names not in the current catalog; may appear in older data.
  avg_flops_32b: {
    description:
      "Legacy single-precision FLOP rate label; prefer avg_flops plus vecpercent_32b from current pipelines.",
  },
  avg_flops_64b: {
    description:
      "Legacy double-precision FLOP rate label; prefer avg_flops plus vecpercent_64b from current pipelines.",
  },
  avg_cpi: {
    description:
      "Legacy cycles-per-instruction style metric when populated (core cycles per retired instruction).",
  },
  avg_page_hitrate: {
    description:
      "Legacy cache or page-hit style metric when site pipelines populate it (not part of the default catalog).",
  },
  avg_fabricbw: {
    description:
      "Legacy label for application fabric traffic; prefer avg_ibbw / max_fabricbw in current metrics.",
  },
  avg_mdcreqs: {
    description:
      "Legacy Lustre metadata client request rate (MDC) when available.",
  },
  avg_mdcwait: {
    description:
      "Legacy average wait time for Lustre metadata client operations.",
  },
  avg_oscreqs: {
    description:
      "Legacy Lustre object storage client (OSC) request rate.",
  },
  avg_oscwait: {
    description:
      "Legacy average wait for Lustre OSC operations.",
  },
  avg_openclose: {
    description:
      "Legacy average open/close operations per second (Lustre client).",
  },
  max_load15: {
    description:
      "Legacy peak 15-minute load average over the job window.",
  },
  avg_pkg_watts: {
    description:
      "Legacy average package power (RAPL or equivalent) in watts.",
  },

  // Job detail API / SPA names (not always monitor-native event names).
  utilization: {
    description: "GPU utilization percentage sampled during the job (job detail series).",
    researcherUse:
      "Under-used GPUs may indicate wrong binding, serialization, or a CPU bottleneck ahead of the GPU.",
  },
  read_bytes: {
    description: "Bytes read via the Lustre client during the job (job detail series).",
    researcherUse:
      "Job-total read volume for checkpoint and post-processing I/O; compare with time-resolved Lustre subplots.",
  },
  write_bytes: {
    description: "Bytes written via the Lustre client during the job (job detail series).",
    researcherUse:
      "Job-total write volume for checkpoint and post-processing I/O; compare with time-resolved Lustre subplots.",
  },
};

/** Job summary Bokeh subplot column names; keep prose in sync with summary_metric_descriptions.py. */
const SUMMARY_PLOT_METRIC_METADATA = {
  cpu: {
    description:
      "CPU cores in use from sampled user, system, and nice time deltas (normalized to cores; one core fully busy ≈ 1.0).",
    researcherUse:
      "Shows whether the CPU is actually busy versus waiting; correlate with I/O and network subplots.",
  },
  mem: {
    description:
      "Resident CPU memory (MemUsed) from the memory monitor, per sample and host (scaled to GiB in the plot label).",
    researcherUse:
      "Footprint and pressure versus node RAM; pairs with host OOM and mem_hwm reasoning.",
  },
  numa_remote_refs: {
    description:
      "Combined rate of NUMA counters (miss, foreign, other_node) indicating memory references served from non-local nodes.",
    researcherUse:
      "High remote NUMA traffic hurts performance: check numactl, first-touch, and MPI rank placement.",
  },
  mbw: {
    description:
      "DRAM bandwidth from Intel integrated memory controller CAS read/write counters (first IMC typename in the job schema with data), in GB/s.",
    researcherUse:
      "Memory bandwidth limits for stencil, sparse, or streaming CPU codes; pairs with the CPU roofline memory roof.",
  },
  amd_mbw: {
    description:
      "DRAM bandwidth summed across AMD Data Fabric memory channels (MBW_CHANNEL_*), in GB/s.",
    researcherUse:
      "Socket DRAM bandwidth for CPU memory-bound kernels on AMD hosts.",
  },
  cpu_flops: {
    description:
      "Floating-point operation rate from the retired FLOPs counter (fp_ops_retired, all precisions; AMD and Intel x86), in GFLOP/s.",
    researcherUse:
      "Computational intensity over time for x86 CPU paths; compare with fabric and I/O subplots.",
  },
  flops64b: {
    description:
      "Double-precision floating-point operation rate from Intel FP_ARITH (instructions times vector lanes) or AMD Zen5 double-precision FLOPs, in GFLOP/s.",
    researcherUse:
      "Computational intensity for FP64-heavy HPC codes versus memory and interconnect limits.",
  },
  flops32b: {
    description:
      "Single-precision floating-point operation rate from Intel FP_ARITH (instructions times vector lanes) or AMD Zen5 FLOPs minus double-precision FLOPs, in GFLOP/s.",
    researcherUse:
      "Computational intensity for FP32-heavy regions versus memory and interconnect limits.",
  },
  instr: {
    description:
      "Retired instruction rate from core performance counters (INST_RETIRED), per second.",
    researcherUse:
      "Pairs with cycles and CPI-style metrics for instruction throughput and stall stories.",
  },
  amd_instr: {
    description:
      "Retired instruction rate from AMD core PMC (INST_RETIRED), per second.",
    researcherUse:
      "Pairs with AMD cycle counters and CPI-style metrics for throughput and stall stories.",
  },
  mcycles: {
    description: "Reference (fixed-frequency) core cycle rate from MPERF, per second.",
    researcherUse: "Reference cycle rate for CPI-style reasoning with retired instructions.",
  },
  acycles: {
    description: "Actual core cycle rate from APERF (frequency-scaled), per second.",
    researcherUse: "Actual cycles for frequency-aware CPI and stall interpretation.",
  },
  amd_mcycles: {
    description: "Reference core cycle rate from AMD MPERF, per second.",
    researcherUse: "Reference cycle rate for AMD CPI-style reasoning.",
  },
  amd_acycles: {
    description: "Actual core cycle rate from AMD APERF, per second.",
    researcherUse: "Actual AMD cycles for frequency-aware interpretation.",
  },
  freq: {
    description:
      "Effective CPU frequency (GHz) from the APERF/MPERF ratio (scaled by a fixed factor in this plot).",
    researcherUse:
      "Thermal throttling, power caps, or turbo behavior under sustained load.",
  },
  watts: {
    description:
      "Intel package power from the RAPL package energy counter (mJ) deltas, in watts.",
    researcherUse:
      "Package power trends versus frequency for power-limited or cooling-limited runs.",
  },
  cha_counter_arc_sum: {
    description:
      "Sum of selected Intel CHA (uncore) arc counters present in the job schema (cache/IMC related events), per second.",
    researcherUse:
      "Coarse uncore, LLC, and coherence pressure for multi-threaded or MPI+OpenMP codes.",
  },
  nv_gpu_util: {
    description:
      "GPU utilization percentage from DCGM or legacy utilization samples (NVIDIA; AMD GPU when the same fields are populated).",
    researcherUse:
      "Idle versus sustained GPU work; low util may mean a CPU preprocessing or dataloader bottleneck.",
  },
  nv_mem_used_mb: {
    description:
      "GPU device memory used (DCGM mem_used_mb), scaled to GiB in the axis label.",
    researcherUse:
      "Framebuffer headroom for GPU OOM diagnosis when correlated with failure time.",
  },
  nv_mem_util_pct: {
    description: "GPU memory utilization percentage from DCGM mem_util when available.",
    researcherUse:
      "GPU OOM risk and fragmentation patterns when viewed over time.",
  },
  nv_tensor_imma_active: {
    description:
      "IMMA (INT8/INT4) tensor-pipe activity percentage from DCGM when available.",
    researcherUse:
      "INT8/INT4 tensor-core phases when tuning quantized or mixed-precision kernels.",
  },
  nv_tensor_hmma_active: {
    description:
      "HMMA (FP16/BF16) tensor-pipe activity percentage from DCGM when available.",
    researcherUse:
      "FP16/BF16 tensor-core phases versus scalar FP pipes for precision policy changes.",
  },
  nv_tensor_dfma_active: {
    description:
      "FP64 FMA pipe busy percentage from DCGM (DFMA), same as FP64 on Hopper/Blackwell; it is not a tensor pipe.",
    researcherUse:
      "Read with FP64 pipe activity for double-precision GPU kernels; FP64 matrix work on tensor cores shows as tensor DMMA.",
  },
  nv_tensor_active: {
    description:
      "Lumped any-tensor-pipe activity percentage from DCGM; shown only when IMMA/HMMA/DFMA splits are absent.",
    researcherUse:
      "Fallback any-pipe tensor activity when IMMA/HMMA/DFMA splits are not present.",
  },
  nv_sm_occupancy: {
    description: "Streaming multiprocessor occupancy percentage from DCGM when available.",
    researcherUse:
      "Occupancy-limited kernels versus other GPU bottlenecks.",
  },
  nv_fp16_active: {
    description: "FP16 pipeline activity percentage from DCGM when available.",
    researcherUse:
      "FP16-dominated regions when changing mixed-precision training or inference.",
  },
  nv_fp32_active: {
    description: "FP32 pipeline activity percentage from DCGM when available.",
    researcherUse:
      "FP32-dominated regions versus lower-precision paths.",
  },
  nv_gpu_mem_bw_gbs: {
    description:
      "Estimated GPU HBM/memory bandwidth from DCGM gpu_mem_bw_bytes_rate, in GB/s.",
    researcherUse:
      "Memory-bound versus compute-bound layers when HBM counters are present.",
  },
  nv_power_w: {
    description:
      "GPU board power draw summed across GPUs (DCGM power_usage), in watts.",
    researcherUse:
      "GPU power headroom, caps, and cooling stress.",
  },
  node_power_est_w: {
    description:
      "Estimated on-node power: module power when a module meter reads above zero, otherwise CPU power (RAPL, or Grace per-socket power summed over sockets) plus summed GPU draw.",
    researcherUse:
      "Blended node power for energy-to-solution comparisons when fragments allow an estimate.",
  },
  nv_gpu_link_gbs: {
    description:
      "PCIe plus NVLink byte rate from DCGM gpu_io_link_total_bytes, in GB/s.",
    researcherUse:
      "Host–device transfer and link saturation versus GPU compute; pairs with the GPU roofline when present.",
  },
  lustre_read_mb_s: {
    description:
      "Lustre client read bandwidth from llite vfs_read_bytes deltas, in MB/s (NFS is plotted separately).",
    researcherUse:
      "Read-heavy parallel I/O and checkpoint patterns; correlate with CPU idle regions.",
  },
  lustre_write_mb_s: {
    description:
      "Lustre client write bandwidth from llite vfs_write_bytes deltas, in MB/s (NFS is plotted separately).",
    researcherUse:
      "Write-heavy I/O storms and checkpoint bursts.",
  },
  liops: {
    description:
      "Lustre client metadata and inode operation rate from summed llite vfs_*_ops counters (open, close, getattr, etc.), per second.",
    researcherUse:
      "Metadata-heavy I/O (small files, directory storms) versus bulk read/write.",
  },
  nfs_read_mb_s: {
    description:
      "NFS client read throughput from normal, direct, and server read byte counters, in MB/s (Lustre is plotted separately).",
    researcherUse:
      "NFS read load for workflows not on Lustre; compare with Lustre subplots in mixed setups.",
  },
  nfs_write_mb_s: {
    description:
      "NFS client write throughput from normal, direct, and server write byte counters, in MB/s (Lustre is plotted separately).",
    researcherUse:
      "NFS write load alongside Lustre when both appear.",
  },
  nfs_iops: {
    description:
      "NFS client read plus write operation rate from READ_ops and WRITE_ops, per second (Lustre metadata IOPS is plotted separately).",
    researcherUse:
      "NFS operation-heavy phases versus byte-heavy streaming.",
  },
  beegfs_read_mb_s: {
    description:
      "BeeGFS client read bandwidth from vfs_read_bytes deltas, in MB/s (Lustre and NFS are plotted separately).",
    researcherUse:
      "BeeGFS read load for workflows not on Lustre/NFS; compare with sibling shared-filesystem subplots in mixed setups.",
  },
  beegfs_write_mb_s: {
    description:
      "BeeGFS client write bandwidth from vfs_write_bytes deltas, in MB/s (Lustre and NFS are plotted separately).",
    researcherUse:
      "BeeGFS write load alongside Lustre/NFS when both appear.",
  },
  beegfs_iops: {
    description:
      "BeeGFS client metadata operation rate from summed vfs_*_ops counters (open, close, getattr, and related), per second.",
    researcherUse:
      "BeeGFS metadata-heavy phases (small files, directory storms) versus bulk read/write.",
  },
  ibbw: {
    description:
      "High-speed fabric data rate from InfiniBand extended port byte counters (receive plus transmit), in MB/s; Omni-Path may fill this when IB bytes are absent.",
    researcherUse:
      "Fabric bytes for MPI and GPU-direct traffic; correlate with CPU FLOPs and GPU util for comms-bound phases.",
  },
  summary_hardware_error_rates: {
    description:
      "Hardware error rates: each subplot is one InfiniBand, Ethernet, or Omni-Path error-style counter when present in this job's schema. Each line is one host over time (events per second from monitor counter deltas divided by elapsed time). Hover a point to identify the host.",
    researcherUse:
      "Spikes can flag link quality, congestion, or driver issues worth correlating with application slowdowns.",
  },
  opa_wait_cong: {
    description:
      "Omni-Path combined rate of port transmit wait and switch congestion counters.",
    researcherUse:
      "Congestion versus raw bandwidth on Omni-Path; pair with fabric bytes and MPI behavior.",
  },
  opa_ecn: {
    description: "Omni-Path combined rate of FECN and BECN receive counters.",
    researcherUse:
      "Explicit congestion signaling on Omni-Path for network-quality diagnosis.",
  },
};

/** Job Detail Bokeh figures (roofline, multiprecision); keep prose in sync with job_detail_bokeh_plot_descriptions.py. */
const JOB_DETAIL_BOKEH_PLOT_METADATA = {
  jobDetailPlot_roofline_cpu: {
    description:
      "CPU roofline: each point is one host and time sample. Horizontal axis is arithmetic intensity (GFLOP/s divided by GB/s memory bandwidth from the same sample). Vertical axis is achieved GFLOP/s. The navy curve is the theoretical roofline for this job using inferred CPU peak FLOPS and memory bandwidth. A sample where one of the summed counters could not be read is left out, not shown as a partial sum; short gaps inside each host series are filled by straight-line interpolation between the neighboring samples.",
    researcherUse:
      "Points below the roof indicate memory-bound or imbalance behavior; points near the ridge show compute-bound phases.",
  },
  jobDetailPlot_roofline_gpu: {
    description:
      "GPU roofline: each point is one host, GPU device, and time sample. Horizontal axis is arithmetic intensity (GPU GFLOP/s divided by GB/s). When usable gpu_mem_bw_bytes_rate samples exist, bandwidth is the monitor's estimated GPU memory bandwidth (same source as Summary HBM BW); otherwise it is PCIe plus NVLink (or Intel Xe Link) byte rate. Vertical axis is GPU GFLOP/s. The navy curve uses inferred host-level peaks matched to that bandwidth axis. A sample where one of the summed counters could not be read is left out, not shown as a partial sum; short gaps inside each host series are filled by straight-line interpolation between the neighboring samples.",
    researcherUse:
      "Use Memory BW mode for device-memory-bound phases and PCIe/NvLink mode for interconnect-limited phases relative to the matching roof.",
  },
  jobDetailPlot_multiprecision_cpu: {
    description:
      "CPU multiprecision mix: wedge areas show each precision's share of busy FP instructions (FP64, FP32, FP16) plus SVE INT16/INT8 instructions, from avg_fp64_instr / avg_fp32_instr / avg_fp16_instr and avg_arm_int16_ops / avg_arm_int8_ops (Ginstr/s; idle excluded). On Grace these are speculative instruction counts, which slightly over-count retired work; on Intel they are retired FP_ARITH instructions. A vector instruction counts once whatever its width, so wedges are FP instruction shares, not FLOP shares, except on AMD Zen5, whose counters split FLOPs (not instructions) into FP64 and FP32 (bf16 included). Zen3 and Zen4 have no precision split, so their jobs show no CPU pie.",
    researcherUse:
      "Compare FP64 versus FP32 and FP16 instruction share (and INT16/INT8) when tuning numerical precision; use avg_flops and the CPU roofline for FLOP/s.",
  },
  jobDetailPlot_multiprecision_gpu: {
    description:
      "GPU multiprecision mix: wedge areas show each pipe's share of busy time (pipe busy share, not FLOPs; idle excluded). Tensor IMMA (INT8/INT4), Tensor HMMA (FP16/BF16/TF32/FP8), Tensor DMMA (FP64) and Tensor (unattributed: tensor activity no split explains) replace lumped tensor_active when splits are present; FP16 / FP32 / FP64 and Integer pipe complete the pie.",
    researcherUse:
      "Use it to spot FP16-heavy kernels versus FP32/64 or tensor-pipe-dominated phases.",
  },
  summary_hardware_error_rates: {
    description:
      "Hardware error rates: each subplot is one InfiniBand, Ethernet, or Omni-Path error-style counter when present in this job's schema. Each line is one host over time (events per second from monitor counter deltas divided by elapsed time). Hover a point to identify the host.",
    researcherUse:
      "Spikes can flag link quality, congestion, or driver issues worth correlating with application slowdowns.",
  },
  jobDetailPlot_type_detail_rates: {
    description:
      "On-device rates: each subplot is one monitor event for this type, with one line per host over the job window. Values are device-aggregated rates (arc) or sampled values depending on the type. A sample where one of the summed counters could not be read is left out, not shown as a partial sum; short gaps inside each host series are filled by straight-line interpolation between the neighboring samples.",
    researcherUse:
      "Use these to compare hosts and spot device-level imbalance or stalls for the selected type.",
  },
  typeDetailHeading_rates: {
    description:
      "Rates Aggregated over devices: time-series plots of per-host device rates for every event in this monitor type.",
    researcherUse: "Scan for hosts or events that diverge from the job majority.",
  },
  typeDetailHeading_counts: {
    description:
      "Counts Aggregated over devices and hosts: table of summed counter samples across devices and hosts at each time for this type.",
    researcherUse: "Use totals when comparing volume across events rather than rates.",
  },
};

export const VARIABLE_METADATA = {
  ...MONITOR_EVENT_METADATA_LEGACY,
  ...MONITOR_EVENT_METADATA,
  ...JOB_ACCOUNTING_AND_DERIVED_METADATA,
  ...SUMMARY_PLOT_METRIC_METADATA,
  ...JOB_DETAIL_BOKEH_PLOT_METADATA,
};

/** First token before whitespace or bracket, which matches stored metric names. */
export function normalizeVariableKey(name: unknown): string {
  if (typeof name !== "string") return "";
  const t = name.trim();
  if (!t) return "";
  const head = t.split(/\s+/)[0];
  return head.split("[")[0].trim();
}

export function getVariableTooltipContent(name: unknown) {
  const key = normalizeVariableKey(name);
  if (!key) return null;
  const entry = VARIABLE_METADATA[key as keyof typeof VARIABLE_METADATA] as
    | { description?: string; researcherUse?: string | null }
    | undefined;
  let description;
  if (entry?.description && String(entry.description).trim()) {
    description = entry.description.trim();
  } else {
    description = `Telemetry variable '${key}' collected by HPCPerfStats.`;
  }
  const researcherUse =
    entry?.researcherUse && String(entry.researcherUse).trim()
      ? entry.researcherUse.trim()
      : null;
  return { description, researcherUse };
}

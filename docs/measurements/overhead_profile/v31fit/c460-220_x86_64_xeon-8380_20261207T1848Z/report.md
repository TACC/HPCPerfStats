# hpcperfstatsd overhead profile — c460-220 (x86_64, Intel(R) Xeon(R) Platinum 8380 CPU @ 2.30GHz)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 1.543 [1.348, 1.738] /s | 0.9119 [0.8457, 0.9781] core-s/h | 3400 [3400, 3400] MHz | 0.02931 [0.02899, 0.02962] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 0.9119 [0.8457, 0.9781] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 21.89 [20.3, 23.47] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.02533 [0.02443, 0.02624] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0003166 [0.0003053, 0.0003279] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.1533 [0.1333, 0.1733] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 0.7534 [0.7234, 0.7834] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.002529 [0.002396, 0.002662] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.005162 [0.004426, 0.005898] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 0.7453 [0.7191, 0.7714] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 6.81 [6.575, 7.045] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 7.374 [7.096, 7.651] CPU-ms |
| CPU per send (`cost_ms_per_send`) | 3.429 CPU-ms |
| RSS steady state (`daemon_rss_mib`) | 3.503 [3.354, 3.651] MiB |
| PSS steady state (`daemon_pss_mib`) | 1.367 [1.202, 1.532] MiB |
| USS steady state (`daemon_uss_mib`) | 1.303 [1.137, 1.469] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 3.506 [3.277, 3.734] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 3.867 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 0.9279 [0.7623, 1.094] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.3664 [-0.1129, 0.8458] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | -0.01415 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | NOT_MEASURED (no helper process (standalone DCGM) sampled in ALL legs) |
| Threads (`daemon_threads`) | 1 [1, 1] count |
| Open FDs (`daemon_fds`) | 702 [702, 702] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 692 [692, 692] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 1.543 [1.348, 1.738] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.2324 [0.175, 0.2899] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 33.21 [33.19, 33.23] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 2.803e+06 [2.777e+06, 2.829e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 916.1 [816.3, 1016] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 2105 [2070, 2139] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 2.336e+05 [2.314e+05, 2.358e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 1.22 [1.185, 1.255] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.1734 [0.1498, 0.197] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.08617 [0.08161, 0.09072] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.002656 [0.001275, 0.004037] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 3.225 [3.203, 3.246] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 0.755 [0.5993, 0.9107] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.000928 [0.000258, 0.001598] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 88.06 [68.74, 107.4] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 61.26 [3.147, 119.4] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 69.51 [52.91, 86.11] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -103.6 [-341.2, 134.1] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 0.2072 [0.07574, 0.3387] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 49 [15.34, 82.65] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | 0.004904 [-0.005243, 0.01505] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 1 [0.9997, 1.001] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 1 [0.9996, 1.001] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 4057 [1907, 6207] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.01297 [0.008651, 0.01729] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | 0.002593 [-0.006497, 0.01168] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.6042 | 0.4624 [0.408, 0.5169] | 0.1418 | 0 | 0.507 | — | — | 0.2797 | 0.3579 | 0 | 8.753e+05 | 0.388 | 0 | 0.001437 |  |
| x86_perf | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx | 0.5766 | 0.3572 [0.3151, 0.3993] | 0.2194 | 0 | 0.3916 | — | — | 0.6726 | 0.6817 | 0 | 1.913e+06 | 0.0007408 | 692 | 0 |  |
| ib_mad | host_opa | -0.124 | 0.01613 [0.0136, 0.01866] | -0.1401 | 0 | 0.01769 | — | — | 0.02513 | 0.02774 | 0 | 1.429e+04 | 1.688e-09 | 0 | 0 |  |

Framework (NONE): 0.08346 core-s/h
Interaction residual: -0.007274 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 6.521 | 6.559 | 0.03852 |
| host_proc | 63 | 1.772 | 1.786 | 0.01323 |
| lustre_osc | 63 | 1.492 | 1.503 | 0.01106 |
| host_cpu | 63 | 1.421 | 1.431 | 0.01049 |
| lustre_llite | 63 | 1.092 | 4.054 | 2.962 |
| host_net | 63 | 0.8635 | 0.8742 | 0.01074 |
| host_nfs | 63 | 0.6876 | 0.6933 | 0.005709 |
| intel_x86_uncore_imc_icx | 63 | 0.4075 | 0.4098 | 0.002283 |
| host_opa | 63 | 0.1523 | 0.1531 | 0.0007861 |
| host_mem | 63 | 0.1439 | 0.145 | 0.001129 |
| host_ps | 63 | 0.1394 | 0.14 | 0.0005723 |
| lustre_mdc | 63 | 0.1217 | 0.1227 | 0.0009958 |
| host_vm | 63 | 0.1184 | 0.1198 | 0.001413 |
| host_numa | 63 | 0.1124 | 0.1129 | 0.00054 |
| beegfs_client | 63 | 0.1021 | 0.1039 | 0.001827 |
| host_roofline_peak | 63 | 0.09788 | 0.1559 | 0.05805 |
| host_tmpfs | 63 | 0.08497 | 0.08577 | 0.0008316 |
| intel_x86_rapl | 63 | 0.03694 | 0.03723 | 0.000299 |
| host_block | 63 | 0.02897 | 0.02954 | 0.0005732 |
| host_sysv_shm | 63 | 0.02498 | 0.0253 | 0.0003301 |
| host_vfs | 63 | 0.01933 | 0.01946 | 0.0001288 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 80 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0001 | 44 | 0.6 | 1.43 |
| ALL - NONE | 6 | 0.0001 | 51 | 0.6 | 2.11 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 650030 | hpcperfstatsd | 0.923 | 0.16 | 0.76 | 1.541 | 0.99 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.03078 | 796.8/3400/3400 | 1.541 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.02992 | 797.8/3400/3400 | 1.78 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.02274 | 798/3400/3400 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.02913 | 798.8/3400/3400 | — |  |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.02278 | 795/3400/3400 | 1.44 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.0225 | 797.7/3400/3400 | 1.033 | host_opa |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.02933 | 797.7/3400/3400 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx |
| performance-b2-ALL-first | performance | ok | False | 0.03017 | 789.9/3400/3400 | 1.661 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.03037 | 797.7/3400/3400 | 1.391 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.02257 | 797.7/3400/3400 | 1.033 |  |
| performance-b2-OFF- | performance | ok | False | 0.02909 | 792.9/3400/3400 | — |  |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.02282 | 797.7/3400/3400 | 1.391 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.0222 | 797.9/3400/3400 | 1.033 | host_opa |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.0297 | 798/3400/3400 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx |
| performance-b3-ALL-first | performance | ok | False | 0.03058 | 797.7/3400/3400 | 1.451 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.02959 | 798/3400/3400 | 1.435 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.03037 | 797.8/3400/3400 | 1.212 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.02326 | 798/3400/3400 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.02928 | 791.5/3400/3400 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.02972 | 798.8/3400/3400 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.03012 | 797.6/3400/3400 | 1.453 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.02465 | 795.3/3400/3400 | 1.434 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.0226 | 798.2/3400/3400 | 1.033 | host_opa |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.02933 | 797.8/3400/3400 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_icx |

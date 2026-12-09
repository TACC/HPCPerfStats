# hpcperfstatsd overhead profile — c571-002 (x86_64, AMD EPYC 9555 64-Core Processor)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 2.171 [2.166, 2.176] /s | 2.351 [2.164, 2.539] core-s/h | 2301 [2301, 2301] MHz | 0.03797 [0.03568, 0.04026] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 2.351 [2.164, 2.539] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 56.43 [51.93, 60.93] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.06532 [0.06469, 0.06594] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0005103 [0.0005054, 0.0005152] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.09669 [0.05666, 0.1367] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 2.254 [2.225, 2.283] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.0007612 [0.0007332, 0.0007893] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.002542 [0.002412, 0.002672] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 2.215 [2.099, 2.331] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 19.31 [19.17, 19.45] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 19.68 [19.42, 19.94] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 29.67 [29.64, 29.7] MiB |
| PSS steady state (`daemon_pss_mib`) | 25.14 [25.11, 25.17] MiB |
| USS steady state (`daemon_uss_mib`) | 22.66 [22.64, 22.69] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 30.36 [30.17, 30.54] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 30.55 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 22.16 [22.13, 22.19] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 2.991 [2.658, 3.325] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | 0.01249 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | 53.98 [53.98, 53.98] MiB |
| Threads (`daemon_threads`) | 2 [2, 2] count |
| Open FDs (`daemon_fds`) | 475 [475, 475] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 434 [434, 434] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 2.171 [2.166, 2.176] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.5321 [0.4464, 0.6178] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 22.43 [22.43, 22.44] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 3.901e+06 [3.892e+06, 3.91e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 960.3 [960, 960.5] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 2870 [2861, 2880] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 3.251e+05 [3.243e+05, 3.258e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 0.3898 [0.3532, 0.4264] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.1631 [0.138, 0.1882] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.3166 [0.2951, 0.3382] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.184 [0.178, 0.19] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 28.89 [28.88, 28.9] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 2.413 [1.882, 2.943] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.02491 [0.02196, 0.02785] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 2084 [2044, 2125] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | -84.8 [-119.2, -50.36] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 36.53 [7.35, 65.71] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -461 [-1616, 694.5] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | -3.643 [-19.51, 12.22] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 73.65 [50.53, 96.77] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | 0.04369 [0.01243, 0.07494] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 1.004 [1.003, 1.004] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 1.005 [1.005, 1.006] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 2.982e+04 [791.7, 5.884e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.02384 [0.01868, 0.02899] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | -0.008719 [-0.03177, 0.01434] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| dcgm_gpu | nvidia_gpu | 2.091 | 1.682 [1.487, 1.877] | 0.4085 | 0.00073 | 0.7153 | — | — | 20.82 | 25.62 | 0 | 9.65e+04 | 0.01224 | 0 | 0.1705 |  |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.6732 | 0.3987 [0.3521, 0.4453] | 0.2942 | -0.01963 | 0.1695 | — | — | 0.3104 | 0.3729 | 0 | 1.119e+06 | 0.001118 | 0 | 0.0028 |  |
| x86_perf | amd_x86_rapl, amd_x86_uncore_df_turin, host_cpu_hw | 97.5 | 0.1788 [0.1581, 0.1994] | 97.03 | 0.2937 | 0.07603 | — | — | 0.4479 | 0.4323 | 0 | 2.659e+06 | 0.06761 | 434 | -6.75e-07 |  |
| ib_mad | host_ib, host_opa | 0.5233 | 0.03539 [0.0312, 0.03958] | 0.4542 | 0.0337 | 0.01505 | — | — | 0.0276 | 0.03281 | 0 | 1.139e+04 | 1.067 | 0 | -7.138e-06 |  |

Framework (NONE): 0.03453 core-s/h
Interaction residual: 0.02187 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| nvidia_gpu | 63 | 15.95 | 16.02 | 0.07521 |
| host_cpu_hw | 63 | 4.461 | 4.477 | 0.01677 |
| host_cpu | 63 | 2.159 | 2.171 | 0.01166 |
| host_proc | 63 | 1.846 | 1.855 | 0.009207 |
| host_numa | 63 | 0.4978 | 0.5002 | 0.002472 |
| host_net | 63 | 0.4244 | 0.4264 | 0.002009 |
| host_mem | 63 | 0.3298 | 0.3312 | 0.001363 |
| host_nfs | 63 | 0.2236 | 0.2246 | 0.001012 |
| host_ps | 63 | 0.1747 | 0.1756 | 0.0009345 |
| host_ib | 63 | 0.1524 | 1.041 | 0.889 |
| host_block | 63 | 0.1368 | 0.1373 | 0.0005034 |
| amd_x86_uncore_df_turin | 63 | 0.1319 | 0.1336 | 0.001698 |
| host_opa | 63 | 0.1231 | 0.1237 | 0.0005472 |
| host_vm | 63 | 0.1209 | 0.1215 | 0.0005325 |
| beegfs_client | 63 | 0.09919 | 0.1005 | 0.001273 |
| host_roofline_peak | 63 | 0.07981 | 4.218 | 4.138 |
| host_tmpfs | 63 | 0.04141 | 0.04166 | 0.0002628 |
| amd_x86_rapl | 63 | 0.02745 | 0.03484 | 0.007387 |
| host_vfs | 63 | 0.02393 | 0.02403 | 0.0001071 |
| host_sysv_shm | 63 | 0.01683 | 0.01692 | 0.0001002 |
| lustre_llite | 63 | 0.008392 | 0.008413 | 3.425e-05 |
| lustre_mdc | 63 | 0.0002954 | 0.0002993 | 6.476e-06 |
| lustre_osc | 63 | 0.0002567 | 0.0002583 | 3.571e-06 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 128 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0270 | 2,054 | 16.0 | 13.12 |
| ALL - NONE | 6 | 0.0270 | 2,050 | 16.0 | 13.18 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 858713 | hpcperfstatsd | 2.34 | 0.08004 | 2.261 | 2.178 | 1 |
| 858718 | cuda0006f8001bf | 0 | 0 | 0 | 0 | 0 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.06268 | 2301/2301/4477 | 2.178 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.0637 | 2301/2301/4473 | 2.172 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.03263 | 2301/2301/4496 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.03809 | 2301/2301/4472 | — |  |
| performance-b1-SOLO-dcgm_gpu | performance | ok | False | 0.03301 | 2301/2301/4466 | 1.052 | nvidia_gpu |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.0327 | 2301/2301/4476 | 1.036 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.03204 | 2301/2301/4465 | 2.1 | host_ib, host_opa |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.06159 | 2301/2301/4469 | 1.101 | amd_x86_uncore_df_turin, amd_x86_rapl, host_cpu_hw |
| performance-b2-ALL-first | performance | ok | False | 0.06267 | 2301/2301/4469 | 2.169 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.06242 | 2301/2301/4498 | 2.169 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.03249 | 2301/2301/4494 | 1.033 |  |
| performance-b2-OFF- | performance | ok | False | 0.03762 | 2301/2301/4456 | — |  |
| performance-b2-SOLO-dcgm_gpu | performance | ok | False | 0.03313 | 2301/2301/4475 | 1.05 | nvidia_gpu |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.03244 | 2301/2301/4482 | 1.034 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.03327 | 2301/2301/4477 | 2.101 | host_ib, host_opa |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.06141 | 2301/2301/4490 | 1.101 | amd_x86_uncore_df_turin, amd_x86_rapl, host_cpu_hw |
| performance-b3-ALL-first | performance | ok | False | 0.0627 | 2301/2301/4473 | 2.168 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.06309 | 2301/2301/4462 | 2.168 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.06289 | 2301/2301/4471 | 1.582 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.03241 | 2301/2301/4475 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.03824 | 2301/2301/4488 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.03793 | 2301/2301/4475 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.06311 | 2301/2301/4460 | 2.171 | amd_x86_uncore_df_turin, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-dcgm_gpu | performance | ok | False | 0.03298 | 2301/2301/4464 | 1.035 | nvidia_gpu |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.03261 | 2301/2301/4464 | 1.033 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.03246 | 2301/2301/4478 | 2.1 | host_ib, host_opa |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.06223 | 2301/2301/4460 | 1.102 | amd_x86_uncore_df_turin, amd_x86_rapl, host_cpu_hw |

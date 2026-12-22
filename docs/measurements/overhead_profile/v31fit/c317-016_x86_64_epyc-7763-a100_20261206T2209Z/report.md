# hpcperfstatsd overhead profile — c317-016 (x86_64, AMD EPYC 7763 64-Core Processor)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 12.73 [12.43, 13.03] /s | 730.5 [724.6, 736.3] core-s/h | 1794 [1794, 1794] MHz | 0.06025 [0.05064, 0.06987] cores |

> baseline_drift — governor `performance` for NONE, ALL: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 730.5 [724.6, 736.3] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 1.753e+04 [1.739e+04, 1.767e+04] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 20.29 [20.13, 20.45] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.1585 [0.1573, 0.1598] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 4.57 [4.361, 4.78] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 725.9 [720.1, 731.7] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 20.01 [19.69, 20.33] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 22.07 [21.97, 22.18] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 24.75 [24.05, 25.44] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 33.43 [31.64, 35.22] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 36.32 [32.71, 39.93] CPU-ms |
| CPU per send (`cost_ms_per_send`) | 38.81 [31.78, 45.85] CPU-ms |
| RSS steady state (`daemon_rss_mib`) | 150 [148.9, 151] MiB |
| PSS steady state (`daemon_pss_mib`) | 141 [139.9, 142.1] MiB |
| USS steady state (`daemon_uss_mib`) | 134.1 [132.9, 135.3] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 150.1 [149, 151.2] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 151.8 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 127.6 [126.4, 128.7] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 1.259 [1.029, 1.489] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | -0.3363 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | 132.4 [132.1, 132.7] MiB |
| Threads (`daemon_threads`) | 7 [7, 7] count |
| Open FDs (`daemon_fds`) | 436 [436, 436] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 394 [394, 394] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 12.73 [12.43, 13.03] /s |
| Minor faults (`daemon_minflt_per_s`) | 4.911 [4.498, 5.325] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 26.3 [26.29, 26.31] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 3.961e+06 [3.954e+06, 3.968e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 947.4 [939.5, 955.3] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 2909 [2905, 2913] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 3.301e+05 [3.295e+05, 3.306e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 0.1643 [0.1621, 0.1665] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.07805 [0.0756, 0.08051] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.3515 [-0.1373, 0.8403] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.3248 [0.2561, 0.3935] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 149 [147.9, 150] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 726.2 [706.1, 746.3] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.2015 [0.1917, 0.2112] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 1357 [1329, 1385] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 276.2 [233.7, 318.8] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 83.66 [77.21, 90.11] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | 203.9 [-811.9, 1220] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 2.71 [2.422, 2.999] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 88.07 [43.42, 132.7] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.05752 [-0.1383, 0.02329] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 0.9989 [0.9988, 0.9991] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 1 [0.9999, 1.001] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 7.169e+04 [3.571e+04, 1.077e+05] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.005993 [0.005324, 0.006663] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | 0.01186 [-0.003934, 0.02765] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| dcgm_gpu | nvidia_gpu | 743 | 739 [733.4, 744.6] | 3.952 | -0.006635 | 1.012 | — | — | 131.5 | 145.2 | 0.009099 | 4.63e+04 | 6.936 | 0 | 0.2042 |  |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 1.866 | 1.696 [1.523, 1.869] | 0.1698 | -8.526e-05 | 0.002322 | — | — | 0.3819 | 0.4935 | 0.0117 | 1.358e+06 | 0.3309 | 0 | 0.005768 |  |
| x86_perf | amd_x86_rapl, amd_x86_uncore_df_milan, host_cpu_hw | 29.2 | 0.7211 [0.6468, 0.7954] | 28.5 | -0.01974 | 0.0009872 | — | — | 0.4418 | 0.5102 | 0.0117 | 2.536e+06 | 0.06705 | 394 | 0 |  |
| ib_mad | host_ib | 0.3743 | 0.2676 [0.2389, 0.2963] | 0.1132 | -0.006533 | 0.0003662 | — | — | 0.1822 | 0.3741 | 0.00953 | 1.931e+04 | 4.764 | 0 | 0 |  |

Framework (NONE): 0.2532 core-s/h
Interaction residual: -11.48 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 12.71 | 12.82 | 0.1136 |
| host_proc | 63 | 7.521 | 7.612 | 0.09041 |
| host_cpu | 63 | 4.781 | 4.824 | 0.04295 |
| nvidia_gpu | 63 | 3.137 | 11.85 | 8.71 |
| lustre_osc | 63 | 2.647 | 2.673 | 0.0259 |
| host_ib | 63 | 2.547 | 7.668 | 5.121 |
| lustre_llite | 63 | 2.229 | 3.332 | 1.103 |
| beegfs_client | 63 | 2.064 | 2.096 | 0.03237 |
| host_net | 63 | 1.748 | 1.768 | 0.01964 |
| host_nfs | 63 | 0.7686 | 0.7762 | 0.007612 |
| lustre_mdc | 63 | 0.322 | 0.3263 | 0.004363 |
| host_block | 63 | 0.2597 | 0.2624 | 0.00279 |
| host_numa | 63 | 0.252 | 0.2553 | 0.003323 |
| host_ps | 63 | 0.2519 | 0.2537 | 0.001959 |
| host_mem | 63 | 0.247 | 0.2498 | 0.002808 |
| host_vm | 63 | 0.2236 | 0.2262 | 0.00267 |
| host_roofline_peak | 63 | 0.2111 | 1.9 | 1.689 |
| host_tmpfs | 63 | 0.1371 | 0.1393 | 0.002583 |
| amd_x86_uncore_df_milan | 63 | 0.1347 | 0.1425 | 0.007756 |
| amd_x86_rapl | 63 | 0.09882 | 0.1531 | 0.05425 |
| host_vfs | 63 | 0.05898 | 0.06072 | 0.001739 |
| host_sysv_shm | 63 | 0.04161 | 0.0422 | 0.0008234 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 128 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0079 | 1,006 | 7.9 | 7.87 |
| ALL - NONE | 6 | 0.0101 | 1,350 | 10.5 | 7.48 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 1836634 | hpcperfstatsd | 729.1 | 4.462 | 724.7 | 2.72 | 1 |
| 1836622 | hpcperfstatsd | 2.902 | 0.2401 | 2.661 | 6.219 | 1 |
| 1836633 | cache_mgr_main | 0.2897 | 0.04002 | 0.2601 | 2.527 | 0.1643 |
| 1836632 | cache_mgr_event | 0.225 | 0.02001 | 0.1801 | 0.9998 | 1 |
| 1836630 | hpcperfstatsd | 0.005546 | 0 | 0 | 0.01612 | 0.02617 |
| 1836631 | hpcperfstatsd | 0.005408 | 0 | 0 | 0.01612 | 0.02617 |
| 1836629 | cuda00065800197 | 0 | 0 | 0 | 0 | 0 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.2624 | 1379/1794/3519 | 12.5 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.2632 | 1430/1794/3523 | 12.48 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.04472 | 1431/1794/3520 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.06942 | 1429/1794/3517 | — |  |
| performance-b1-SOLO-dcgm_gpu | performance | ok | False | 0.2536 | 1429/1794/3519 | 8.236 | nvidia_gpu |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.04593 | 1430/1794/3517 | 1.381 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.04484 | 1430/1794/3517 | 5.8 | host_ib |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.07541 | 1424/1794/3519 | 1.102 | amd_x86_uncore_df_milan, amd_x86_rapl, host_cpu_hw |
| performance-b2-ALL-first | performance | ok | False | 0.2599 | 1430/1794/3519 | 12.79 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.2611 | 1421/1794/3519 | 13.08 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.04425 | 1431/1794/3516 | 1.037 |  |
| performance-b2-OFF- | performance | ok | False | 0.05019 | 1372/1794/3518 | — |  |
| performance-b2-SOLO-dcgm_gpu | performance | ok | False | 0.2547 | 1430/1794/3519 | 7.802 | nvidia_gpu |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.06511 | 1432/1794/3517 | 1.351 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.04473 | 1429/1794/3518 | 5.794 | host_ib |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.05524 | 1432/1794/3519 | 1.102 | amd_x86_uncore_df_milan, amd_x86_rapl, host_cpu_hw |
| performance-b3-ALL-first | performance | ok | False | 0.2624 | 1429/1794/3536 | 12.85 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.2613 | 1380/1794/3519 | 12.68 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.2783 | 1431/1794/3519 | 8.954 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.04428 | 1432/1794/3518 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.06917 | 1429/1794/3518 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.05223 | 1431/1794/3518 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.2621 | 1429/1794/3519 | 12.48 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-dcgm_gpu | performance | ok | False | 0.2499 | 1431/1794/3519 | 7.873 | nvidia_gpu |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.04525 | 1351/1794/3518 | 1.365 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.04443 | 1429/1794/3518 | 5.801 | host_ib |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.05538 | 1428/1794/3519 | 1.101 | amd_x86_uncore_df_milan, amd_x86_rapl, host_cpu_hw |

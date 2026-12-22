# hpcperfstatsd overhead profile — c318-005 (x86_64, AMD EPYC 9454 48-Core Processor)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 6.167 [6.142, 6.192] /s | 1.721 [1.604, 1.837] core-s/h | 3797 [3797, 3798] MHz | 0.03823 [0.0374, 0.03907] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 1.721 [1.604, 1.837] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 41.29 [38.5, 44.09] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.04779 [0.04537, 0.05021] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0004978 [0.0004727, 0.000523] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.1601 [0.1401, 0.1801] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 1.564 [1.494, 1.635] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.004814 [0.002875, 0.006752] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.01242 [0.00874, 0.01609] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 1.203 [1.149, 1.257] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 10.06 [9.744, 10.38] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 11.66 [11.34, 11.98] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 3.811 [3.732, 3.89] MiB |
| PSS steady state (`daemon_pss_mib`) | 1.586 [1.575, 1.598] MiB |
| USS steady state (`daemon_uss_mib`) | 1.495 [1.486, 1.504] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 4.074 [3.97, 4.177] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 3.934 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 1.042 [1.031, 1.053] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.1436 [0.1237, 0.1635] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | -0.01893 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | NOT_MEASURED (no helper process (standalone DCGM) sampled in ALL legs) |
| Threads (`daemon_threads`) | 1 [1, 1] count |
| Open FDs (`daemon_fds`) | 326 [326, 326] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 314 [314, 314] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 6.167 [6.142, 6.192] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.2708 [0.2628, 0.2788] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 22.52 [22.51, 22.53] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 2.995e+06 [2.991e+06, 2.999e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 960.6 [960.2, 961] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 2243 [2242, 2245] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 2.496e+05 [2.492e+05, 2.499e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 0.5878 [0.5533, 0.6223] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.1896 [0.1699, 0.2093] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.1052 [0.09936, 0.111] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.01579 [0.0127, 0.01888] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 3.339 [3.26, 3.417] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 1.609 [1.297, 1.92] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.02456 [0.02323, 0.0259] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 1260 [1186, 1334] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 413.2 [371.4, 454.9] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 142.1 [96.33, 187.8] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | 69.8 [-762.1, 901.7] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 0.2983 [0.1723, 0.4243] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 69.53 [32.93, 106.1] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.003724 [-0.06006, 0.05261] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 1.008 [1.008, 1.008] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 1.014 [1.011, 1.016] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 1.97e+05 [-3.637e+05, 7.576e+05] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.0182 [0.01586, 0.02054] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | 0.0007997 [-0.00923, 0.01083] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 1.311 | 1.008 [0.8991, 1.118] | 0.3024 | 0 | 0.5867 | — | — | 0.3378 | 0.436 | 0 | 1.004e+06 | 0.3474 | 0 | 0.008935 |  |
| x86_perf | amd_x86_rapl, amd_x86_uncore_df_genoa, host_cpu_hw | 72.69 | 0.2993 [0.2651, 0.3336] | 72.39 | 0 | 0.1743 | — | — | 0.4907 | 0.5973 | 0 | 1.972e+06 | 0.06715 | 314 | 0.002642 |  |
| ib_mad | host_ib | 0.2452 | 0.1904 [0.157, 0.2239] | 0.05475 | 0 | 0.1109 | — | — | 0.1826 | 0.388 | 0 | 1.393e+04 | 4.762 | 0 | 0 |  |

Framework (NONE): 0.2401 core-s/h
Interaction residual: -0.01766 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 6.392 | 6.426 | 0.03406 |
| host_proc | 63 | 4.851 | 4.884 | 0.03262 |
| host_cpu | 63 | 2.882 | 2.899 | 0.01707 |
| lustre_osc | 63 | 1.894 | 1.904 | 0.01028 |
| host_ib | 63 | 1.811 | 6.434 | 4.623 |
| lustre_llite | 63 | 1.406 | 2.313 | 0.9075 |
| beegfs_client | 63 | 1.3 | 1.341 | 0.04097 |
| host_net | 63 | 0.9474 | 0.9524 | 0.004987 |
| host_nfs | 63 | 0.5745 | 0.5786 | 0.00417 |
| host_block | 63 | 0.2911 | 0.2941 | 0.002922 |
| host_mem | 63 | 0.1865 | 0.1877 | 0.001183 |
| amd_x86_uncore_df_genoa | 63 | 0.1862 | 0.1933 | 0.007083 |
| host_ps | 63 | 0.1754 | 0.1757 | 0.0003555 |
| host_numa | 63 | 0.1705 | 0.171 | 0.0004803 |
| lustre_mdc | 63 | 0.1679 | 0.1696 | 0.00168 |
| host_vm | 63 | 0.1667 | 0.1675 | 0.000847 |
| host_roofline_peak | 63 | 0.14 | 0.4269 | 0.2869 |
| host_tmpfs | 63 | 0.1281 | 0.1295 | 0.00144 |
| amd_x86_rapl | 63 | 0.04927 | 0.07754 | 0.02827 |
| host_vfs | 63 | 0.04256 | 0.04336 | 0.0008128 |
| host_sysv_shm | 63 | 0.02882 | 0.02877 | 0 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 96 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0201 | 1,204 | 12.5 | 16.72 |
| ALL - NONE | 6 | 0.0204 | 1,233 | 12.8 | 16.60 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 1854220 | hpcperfstatsd | 1.752 | 0.1801 | 1.581 | 6.159 | 1 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.06382 | 3221/3797/3959 | 6.159 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.06264 | 3214/3798/3955 | 6.15 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.03929 | 3108/3797/3939 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.03906 | 3159/3797/3973 | — |  |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.05527 | 3242/3797/3997 | 1.335 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.03951 | 3210/3797/4011 | 5.796 | host_ib |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.07871 | 3249/3797/3953 | 1.101 | amd_x86_uncore_df_genoa, amd_x86_rapl, host_cpu_hw |
| performance-b2-ALL-first | performance | ok | False | 0.06306 | 3274/3797/3965 | 6.189 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.06174 | 3270/3798/3949 | 6.184 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.03944 | 3193/3797/3978 | 1.033 |  |
| performance-b2-OFF- | performance | ok | False | 0.03799 | 3131/3797/3962 | — |  |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.03917 | 3127/3797/3988 | 1.407 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.03922 | 3234/3797/3978 | 5.797 | host_ib |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.07632 | 3199/3798/3967 | 1.101 | amd_x86_uncore_df_genoa, amd_x86_rapl, host_cpu_hw |
| performance-b3-ALL-first | performance | ok | False | 0.06232 | 3198/3798/3973 | 6.139 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.06319 | 3265/3797/3910 | 6.18 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.06138 | 3171/3798/3971 | 3.607 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.05475 | 3222/3797/3969 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.03849 | 3225/3797/3968 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.0374 | 3104/3797/3978 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.06343 | 3229/3798/3948 | 6.191 | amd_x86_uncore_df_genoa, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.0396 | 3260/3797/3985 | 1.4 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.03893 | 3236/3797/4010 | 5.794 | host_ib |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.06111 | 3268/3798/3938 | 1.1 | amd_x86_uncore_df_genoa, amd_x86_rapl, host_cpu_hw |

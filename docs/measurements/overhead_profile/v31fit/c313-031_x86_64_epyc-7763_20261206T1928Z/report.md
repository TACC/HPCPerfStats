# hpcperfstatsd overhead profile — c313-031 (x86_64, AMD EPYC 7763 64-Core Processor)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| (not set) | 6.169 [6.146, 6.191] /s | 2.512 [2.321, 2.704] core-s/h | NOT_MEASURED (no scaling_cur_freq in ALL legs) | 0.1504 [0.1488, 0.1519] cores |

> baseline_drift for NONE: comparisons involving them are not citable.

## Headline metrics

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 2.512 [2.321, 2.704] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 60.3 [55.69, 64.9] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.06979 [0.06675, 0.07283] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0005452 [0.0005215, 0.000569] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.2301 [0.1901, 0.2702] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 2.281 [2.191, 2.371] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.004339 [0.003257, 0.005421] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.009041 [0.00593, 0.01215] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 2.288 [2.233, 2.343] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 19.48 [18.88, 20.08] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 22.16 [21.19, 23.12] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 3.872 [3.847, 3.897] MiB |
| PSS steady state (`daemon_pss_mib`) | 1.701 [1.681, 1.722] MiB |
| USS steady state (`daemon_uss_mib`) | 1.597 [1.577, 1.616] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 4.242 [4.23, 4.253] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 3.996 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 1.133 [1.114, 1.153] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | -0.06257 [-0.1441, 0.01897] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | -0.02921 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | NOT_MEASURED (no helper process (standalone DCGM) sampled in ALL legs) |
| Threads (`daemon_threads`) | 1 [1, 1] count |
| Open FDs (`daemon_fds`) | 406 [406, 406] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 394 [394, 394] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 6.169 [6.146, 6.191] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.3838 [0.3722, 0.3955] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 26.31 [26.3, 26.32] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 4.115e+06 [4.109e+06, 4.121e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 960.6 [960.6, 960.6] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 3016 [3010, 3022] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 3.429e+05 [3.424e+05, 3.434e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 0.574 [0.5443, 0.6038] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.1651 [0.1593, 0.1708] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.1333 [0.1254, 0.1411] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.02566 [0.02356, 0.02776] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 3.606 [3.594, 3.618] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 2.227 [1.767, 2.686] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.008431 [-0.003181, 0.02004] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 1130 [1080, 1180] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 22.32 [-1.011, 45.65] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 55.21 [48.31, 62.1] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | 105 [-1153, 1363] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 4.92 [4.552, 5.288] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 88.72 [12.12, 165.3] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.0433 [-0.1072, 0.02065] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 1 [0.9994, 1.001] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 1 [0.999, 1.001] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 2.063e+05 [-2.512e+05, 6.638e+05] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.01005 [0.00871, 0.01138] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | -0.03595 [-0.0863, 0.0144] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block)

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 2.376 | 1.728 [1.532, 1.925] | 0.6472 | 0 | 0.6874 | — | — | 0.3947 | 0.6289 | 0 | 1.465e+06 | 0.3237 | 0 | 0.01569 |  |
| x86_perf | amd_x86_rapl, amd_x86_uncore_df_milan, host_cpu_hw | 26.5 | 0.4371 [0.3716, 0.5025] | 26.06 | 0 | 0.1738 | — | — | 0.4527 | 0.6318 | 0 | 2.621e+06 | 0.068 | 394 | 0.0005058 |  |
| ib_mad | host_ib | 0.945 | 0.2895 [0.2342, 0.3449] | 0.6555 | 0 | 0.115 | — | — | 0.1836 | 0.4193 | 0 | 1.982e+04 | 4.761 | 0 | 0 |  |

Framework (NONE): 0.1881 core-s/h
Interaction residual: -0.1307 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 11.35 | 11.47 | 0.1176 |
| host_proc | 63 | 7.247 | 7.34 | 0.09353 |
| host_cpu | 63 | 5.125 | 5.183 | 0.05818 |
| lustre_osc | 63 | 2.788 | 2.82 | 0.0323 |
| host_ib | 63 | 2.742 | 7.132 | 4.39 |
| lustre_llite | 63 | 2.282 | 3.216 | 0.9344 |
| beegfs_client | 63 | 2.141 | 2.184 | 0.04277 |
| host_net | 63 | 1.794 | 1.815 | 0.02118 |
| host_nfs | 63 | 0.8602 | 0.8689 | 0.008704 |
| lustre_mdc | 63 | 0.4325 | 0.4384 | 0.00598 |
| host_block | 63 | 0.2647 | 0.2676 | 0.002863 |
| host_numa | 63 | 0.2641 | 0.2683 | 0.004221 |
| host_ps | 63 | 0.2571 | 0.2612 | 0.004221 |
| host_mem | 63 | 0.2569 | 0.2601 | 0.003171 |
| host_roofline_peak | 63 | 0.2481 | 0.5495 | 0.3015 |
| host_vm | 63 | 0.2306 | 0.2332 | 0.002588 |
| host_tmpfs | 63 | 0.1462 | 0.1489 | 0.002836 |
| amd_x86_uncore_df_milan | 63 | 0.1221 | 0.1264 | 0.004253 |
| amd_x86_rapl | 63 | 0.08671 | 0.1188 | 0.03206 |
| host_vfs | 63 | 0.05785 | 0.05987 | 0.002027 |
| host_sysv_shm | 63 | 0.0405 | 0.0414 | 0.001062 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 128 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0072 | 1,070 | 8.4 | 6.77 |
| ALL - NONE | 6 | 0.0073 | 1,116 | 8.7 | 6.59 |

## Daemon threads (hottest, first usable ALL leg)

Leg b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 2985213 | hpcperfstatsd | 2.456 | 0.2201 | 2.221 | 6.15 | 1 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| b1-ALL-first | — | ok | False | 0.1535 | — | 6.15 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b1-ALL-second | — | ok | False | 0.1721 | — | 6.194 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b1-NONE- | — | ok | False | 0.1377 | — | 1.033 |  |
| b1-OFF- | — | ok | False | 0.1513 | — | — |  |
| b1-SOLO-filesystem | — | ok | False | 0.1596 | — | 1.355 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b1-SOLO-ib_mad | — | ok | False | 0.1383 | — | 5.797 | host_ib |
| b1-SOLO-x86_perf | — | ok | False | 0.1501 | — | 1.101 | amd_x86_uncore_df_milan, amd_x86_rapl, host_cpu_hw |
| b2-ALL-first | — | ok | False | 0.1521 | — | 6.171 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b2-ALL-second | — | ok | False | 0.1507 | — | 6.158 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b2-NONE- | — | ok | False | 0.1372 | — | 1.033 |  |
| b2-OFF- | — | ok | False | 0.1503 | — | — |  |
| b2-SOLO-filesystem | — | ok | False | 0.1393 | — | 1.36 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b2-SOLO-ib_mad | — | ok | False | 0.1377 | — | 5.791 | host_ib |
| b2-SOLO-x86_perf | — | ok | False | 0.1714 | — | 1.101 | amd_x86_uncore_df_milan, amd_x86_rapl, host_cpu_hw |
| b3-ALL-first | — | ok | False | 0.1737 | — | 6.175 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b3-ALL-second | — | ok | False | 0.1509 | — | 6.164 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b3-CADENCE-60.0 | — | ok | False | 0.151 | — | 3.615 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b3-NONE- | — | ok | False | 0.1356 | — | 1.033 |  |
| b3-OFF- | — | ok | False | 0.1494 | — | — |  |
| b3-OFF-end | — | ok | False | 0.1505 | — | — |  |
| b3-PROFILE- | — | ok | False | 0.1533 | — | 6.195 | amd_x86_uncore_df_milan, amd_x86_rapl, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b3-SOLO-filesystem | — | ok | False | 0.1378 | — | 1.357 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| b3-SOLO-ib_mad | — | ok | False | 0.1376 | — | 5.796 | host_ib |
| b3-SOLO-x86_perf | — | ok | False | 0.1496 | — | 1.102 | amd_x86_uncore_df_milan, amd_x86_rapl, host_cpu_hw |

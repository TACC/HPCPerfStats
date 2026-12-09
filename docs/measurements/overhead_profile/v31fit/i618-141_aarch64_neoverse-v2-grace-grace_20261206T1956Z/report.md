# hpcperfstatsd overhead profile — i618-141 (aarch64, Neoverse-V2)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 6.403 [6.32, 6.486] /s | 1.551 [1.432, 1.669] core-s/h | 3411 [3411, 3411] MHz | 0.03654 [0.03349, 0.0396] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 1.551 [1.432, 1.669] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 37.21 [34.37, 40.06] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.04307 [0.04139, 0.04475] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0002991 [0.0002874, 0.0003108] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.2001 [0.05996, 0.3402] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 1.347 [1.197, 1.497] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.001114 [0.0009206, 0.001308] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.003653 [0.00305, 0.004256] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 1.417 [1.338, 1.497] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 12.36 [11.85, 12.88] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 12.8 [12.49, 13.11] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 4.282 [4.277, 4.287] MiB |
| PSS steady state (`daemon_pss_mib`) | 2.521 [2.516, 2.525] MiB |
| USS steady state (`daemon_uss_mib`) | 2.47 [2.465, 2.475] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 4.188 [4.188, 4.188] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 4.438 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 2.032 [2.027, 2.037] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.04329 [0.03076, 0.05581] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | 0.004306 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | NOT_MEASURED (no helper process (standalone DCGM) sampled in ALL legs) |
| Threads (`daemon_threads`) | 1 [1, 1] count |
| Open FDs (`daemon_fds`) | 1461 [1461, 1461] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 1300 [1300, 1300] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 6.403 [6.32, 6.486] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.03427 [0.03372, 0.03483] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 57.32 [57.29, 57.34] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 4.27e+06 [4.259e+06, 4.282e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 944.4 [944.1, 944.6] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 3124 [3115, 3133] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 3.559e+05 [3.549e+05, 3.568e+05] bytes |
| Daemon IPC (`daemon_ipc`) | NOT_MEASURED (perf stat not run or events not counted) |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | NOT_MEASURED (perf stat not run or events not counted) |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.165 [0.1119, 0.2181] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.003866 [0.0003686, 0.007364] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 4.062 [4.062, 4.062] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 1.715 [1.368, 2.062] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.008172 [0.004693, 0.01165] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 1.438e+04 [1.427e+04, 1.449e+04] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 49.38 [22.23, 76.53] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 60.54 [36.85, 84.24] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -250.3 [-588.7, 88.21] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | NOT_MEASURED (no RAPL powercap or hwmon energy counters readable) |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 57.78 [18.49, 97.08] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.148 [-1.664, 1.368] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 0.9983 [0.983, 1.014] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 0.9994 [0.992, 1.007] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 1.505e+04 [9920, 2.018e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.008239 [-0.0003302, 0.01681] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | 0.1127 [-1.157, 1.383] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.6855 | 0.6855 [0.6051, 0.766] | 0 | 0 | 0.4419 | — | — | 0.2433 | 0.3683 | 0 | 1.032e+06 | 0.5331 | 0 | 0.0006224 |  |
| arm_cpu | host_cpu_hw | 0.5896 | 0.5896 [0.5221, 0.6572] | 0 | 0 | 0.38 | — | — | 0.4208 | 0.4208 | 0 | 3.195e+06 | 0.001308 | 1296 | 0.0001415 |  |
| ib_mad | host_ib | 0.1467 | 0.1467 [0.1189, 0.1744] | 0 | 0 | 0.09473 | — | — | 0.25 | 0.3125 | 0 | 1.301e+04 | 4.764 | 0 | 0.0001388 |  |
| hwmon_power | host_power_socket | 0.141 | 0.141 [0.1251, 0.1569] | 0 | 0 | 0.09096 | — | — | 0.0125 | 0.0125 | 0 | 3852 | 0.08765 | 0 | 0.0001128 |  |
| perf_event | arm_aarch64_imc | 0.003214 | 0.003214 [-0.0005052, 0.006933] | 0 | 0 | 0.002076 | — | — | 0.02083 | 0.02083 | 0 | 1.728e+04 | 1.094e-05 | 4 | -2.985e-05 |  |

Framework (NONE): 0.04529 core-s/h
Interaction residual: -0.06072 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 29.04 | 29.04 | 0.000189 |
| host_cpu | 63 | 3.082 | 3.082 | 0 |
| host_proc | 63 | 3.048 | 3.073 | 0.0254 |
| lustre_osc | 63 | 2.718 | 2.718 | 0.0003125 |
| lustre_llite | 63 | 1.952 | 9.254 | 7.302 |
| host_ib | 63 | 1.596 | 6.932 | 5.336 |
| host_power_socket | 63 | 1.212 | 1.322 | 0.1104 |
| host_nfs | 63 | 0.8498 | 0.8499 | 0.0001624 |
| host_net | 63 | 0.356 | 0.3559 | 1.511e-05 |
| host_numa | 63 | 0.2996 | 0.2996 | 3.492e-07 |
| host_mem | 63 | 0.2126 | 0.2126 | 8.095e-07 |
| host_ps | 63 | 0.2075 | 0.2075 | 6.892e-05 |
| lustre_mdc | 63 | 0.1679 | 0.1683 | 0.0004295 |
| host_vm | 63 | 0.1494 | 0.1536 | 0.004208 |
| host_roofline_peak | 63 | 0.147 | 0.2083 | 0.06141 |
| beegfs_client | 63 | 0.09507 | 0.09501 | 1.633e-05 |
| host_tmpfs | 63 | 0.09363 | 0.09355 | 0 |
| host_block | 63 | 0.09293 | 0.09292 | 7.206e-06 |
| host_sysv_shm | 63 | 0.03149 | 0.03147 | 9.841e-07 |
| host_vfs | 63 | 0.02972 | 0.02972 | 1.529e-05 |
| arm_aarch64_imc | 63 | 0.02851 | 0.02949 | 0.0009844 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group arm_cpu on 144 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0000 | 14,294 | 99.3 | 0.00 |
| ALL - NONE | 6 | 0.0000 | 14,370 | 99.8 | 0.00 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 214917 | hpcperfstatsd | 1.561 | 0.1401 | 1.421 | 6.334 | 1 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.04572 | 3357/3411/3438 | 6.334 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.04314 | 3357/3411/3438 | 6.363 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.02519 | 3357/3411/3438 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.03482 | 3357/3411/3438 | — |  |
| performance-b1-SOLO-arm_cpu | performance | ok | False | 0.04495 | 3357/3411/3438 | 1.036 | host_cpu_hw |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.02876 | 3357/3411/3438 | 1.605 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-hwmon_power | performance | ok | False | 0.02552 | 3357/3411/3438 | 1.033 | host_power_socket |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.0343 | 3357/3411/3438 | 5.799 | host_ib |
| performance-b1-SOLO-perf_event | performance | ok | False | 0.02577 | 3357/3411/3438 | 1.033 | arm_aarch64_imc |
| performance-b2-ALL-first | performance | ok | False | 0.04496 | 3357/3411/3438 | 6.393 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.045 | 3357/3411/3438 | 6.375 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.03358 | 3357/3411/3438 | 1.033 |  |
| performance-b2-OFF- | performance | ok | False | 0.04027 | 3357/3411/3438 | — |  |
| performance-b2-SOLO-arm_cpu | performance | ok | False | 0.04475 | 3357/3411/3438 | 1.034 | host_cpu_hw |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.03482 | 3357/3411/3438 | 1.525 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-hwmon_power | performance | ok | False | 0.0327 | 3357/3411/3438 | 1.189 | host_power_socket |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.02662 | 3357/3411/3438 | 5.796 | host_ib |
| performance-b2-SOLO-perf_event | performance | ok | False | 0.03434 | 3357/3411/3438 | 1.033 | arm_aarch64_imc |
| performance-b3-ALL-first | performance | ok | False | 0.04473 | 3357/3411/3438 | 6.5 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.04475 | 3357/3411/3438 | 6.455 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.04213 | 3357/3411/3438 | 3.83 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.02548 | 3357/3411/3438 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.03576 | 3357/3411/3438 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.03532 | 3357/3411/3438 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.04622 | 3357/3411/3438 | 6.276 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-arm_cpu | performance | ok | False | 0.04311 | 3357/3411/3438 | 1.034 | host_cpu_hw |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.02558 | 3357/3411/3438 | 1.569 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-hwmon_power | performance | ok | False | 0.03492 | 3357/3411/3438 | 1.141 | host_power_socket |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.0267 | 3357/3411/3438 | 5.796 | host_ib |
| performance-b3-SOLO-perf_event | performance | ok | False | 0.03096 | 3357/3411/3438 | 1.033 | arm_aarch64_imc |

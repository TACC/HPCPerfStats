# hpcperfstatsd overhead profile — c642-041 (aarch64, Neoverse-V2)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 6.801 [6.774, 6.829] /s | 0.8559 [0.7893, 0.9225] core-s/h | 3348 [3348, 3348] MHz | 0.02435 [0.02239, 0.0263] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 0.8559 [0.7893, 0.9225] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 20.54 [18.94, 22.14] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.02377 [0.0229, 0.02465] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0003302 [0.000318, 0.0003424] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.1433 [-0.03666, 0.3233] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 0.7101 [0.5401, 0.8801] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.0006947 [0.0002779, 0.001111] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.002376 [0.001685, 0.003067] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 0.7814 [0.7499, 0.8129] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 6.709 [6.555, 6.864] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 7.267 [7.131, 7.403] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 29.64 [29.61, 29.66] MiB |
| PSS steady state (`daemon_pss_mib`) | 25.72 [25.69, 25.75] MiB |
| USS steady state (`daemon_uss_mib`) | 23.57 [23.54, 23.6] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 29.62 [29.53, 29.72] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 29.75 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 22.82 [22.79, 22.85] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.1183 [-0.06421, 0.3008] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | 0.00934 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | 45.44 [45.44, 45.44] MiB |
| Threads (`daemon_threads`) | 2 [2, 2] count |
| Open FDs (`daemon_fds`) | 749 [749, 749] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 650 [650, 650] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 6.801 [6.774, 6.829] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.01241 [0.01046, 0.01436] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 35.28 [35.27, 35.29] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 2.364e+06 [2.354e+06, 2.373e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 960.1 [959.8, 960.4] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 1807 [1800, 1814] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 1.97e+05 [1.962e+05, 1.977e+05] bytes |
| Daemon IPC (`daemon_ipc`) | NOT_MEASURED (perf stat not run or events not counted) |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | NOT_MEASURED (perf stat not run or events not counted) |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.1616 [0.1388, 0.1843] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.02095 [0.02013, 0.02177] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 29.56 [29.56, 29.56] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 0.9367 [0.7452, 1.128] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.002042 [-0.003555, 0.007638] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 7035 [7012, 7059] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 26.71 [4.463, 48.96] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 65.4 [39.47, 91.32] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | 36.93 [-188.7, 262.6] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | NOT_MEASURED (no RAPL powercap or hwmon energy counters readable) |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 36.72 [12.04, 61.41] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.07171 [-0.6134, 0.4699] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 1 [0.9948, 1.006] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 1.001 [0.9955, 1.006] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 8541 [-1804, 1.889e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.01052 [-0.01444, 0.03548] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | -0.0175 [-0.5354, 0.5004] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.3839 | 0.3832 [0.3345, 0.4319] | 0 | 0.0006782 | 0.4477 | — | — | 0.3135 | 1.206 | 0.01625 | 6.867e+05 | 1.001 | 0 | 0.001346 |  |
| arm_cpu | host_cpu_hw | -0.1526 | 0.1135 [0.07713, 0.1498] | 0 | -0.266 | 0.1331 | — | — | 0.2435 | 0.2435 | 0.01625 | 1.637e+06 | 0.0005619 | 648 | 7.118e-05 |  |
| ib_mad | host_ib | 0.131 | 0.05629 [0.03679, 0.07579] | 0 | 0.07467 | 0.06591 | — | — | 0.2708 | 0.3333 | 0.01625 | 1.272e+04 | 4.762 | 0 | 0 |  |
| dcgm_gpu | nvidia_gpu | 0.02629 | 0.02562 [0.002042, 0.0492] | 0 | 0.0006672 | 0.03025 | — | — | 21.44 | 25.69 | 0.01625 | 1.38e+04 | 6.214e-06 | 0 | 0.008936 |  |
| hwmon_power | host_power_socket | 0.09808 | 0.02406 [0.006788, 0.04132] | 0 | 0.07402 | 0.02819 | — | — | 0.04167 | 0.04167 | 0.01625 | 4552 | 6.179e-06 | 0 | 0 |  |
| perf_event | arm_aarch64_imc | 0.000302 | -0.04107 [-0.06136, -0.02078] | 0 | 0.04137 | -0.04789 | — | — | 0.02083 | 0.02083 | 0.01625 | 8651 | 1.235e-05 | 2 | 0 |  |

Framework (NONE): 0.08064 core-s/h
Interaction residual: 0.2137 core-s/h — large: cite per-driver numbers as approximate

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 61

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 61 | 8.07 | 8.07 | 0 |
| host_proc | 61 | 1.979 | 1.995 | 0.01593 |
| lustre_osc | 61 | 1.584 | 1.584 | 9.133e-05 |
| host_cpu | 61 | 1.037 | 1.037 | 1.475e-06 |
| nvidia_gpu | 61 | 0.9662 | 0.9913 | 0.02503 |
| lustre_llite | 61 | 0.8735 | 1216 | 1215 |
| host_ib | 61 | 0.8498 | 5.752 | 4.902 |
| host_power_socket | 61 | 0.5863 | 0.5863 | 3.492e-06 |
| host_mem | 61 | 0.5731 | 0.5731 | 1.344e-06 |
| host_nfs | 61 | 0.5376 | 0.5378 | 0.0002412 |
| host_net | 61 | 0.4903 | 0.4903 | 0 |
| host_numa | 61 | 0.3707 | 0.3707 | 0 |
| host_ps | 61 | 0.1247 | 0.1247 | 5.082e-07 |
| lustre_mdc | 61 | 0.1084 | 0.1084 | 5.082e-07 |
| host_vm | 61 | 0.1061 | 0.1062 | 0.0001041 |
| host_block | 61 | 0.09044 | 0.09041 | 1.033e-06 |
| beegfs_client | 61 | 0.08837 | 0.08828 | 0 |
| host_roofline_peak | 61 | 0.08628 | 0.5828 | 0.4966 |
| host_tmpfs | 61 | 0.06477 | 0.06469 | 0 |
| host_sysv_shm | 61 | 0.02085 | 0.02082 | 0 |
| host_vfs | 61 | 0.02 | 0.02 | 1.041e-05 |
| arm_aarch64_imc | 61 | 0.0106 | 0.01107 | 0.0004683 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group arm_cpu on 72 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0000 | 6,986 | 97.0 | 0.00 |
| ALL - NONE | 6 | 0.0000 | 7,012 | 97.4 | 0.00 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 195093 | hpcperfstatsd | 0.8394 | 0.1001 | 0.7204 | 6.772 | 1 |
| 195098 | cuda000b80002e1 | 0 | 0 | 0 | 0 | 0 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.02436 | 3330/3348/3375 | 6.772 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.02502 | 3330/3348/3375 | 6.812 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.02458 | 3330/3348/3375 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.02427 | 3330/3348/3375 | — |  |
| performance-b1-SOLO-arm_cpu | performance | ok | False | 0.02436 | 3330/3348/3375 | 1.034 | host_cpu_hw |
| performance-b1-SOLO-dcgm_gpu | performance | ok | False | 0.02391 | 3330/3348/3375 | 1.033 | nvidia_gpu |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.02467 | 3330/3348/3375 | 2.058 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-hwmon_power | performance | ok | False | 0.02453 | 3330/3348/3375 | 1.033 | host_power_socket |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.03016 | 3330/3348/3375 | 5.796 | host_ib |
| performance-b1-SOLO-perf_event | performance | ok | False | 0.02422 | 3330/3348/3375 | 1.033 | arm_aarch64_imc |
| performance-b2-ALL-first | performance | ok | False | 0.02439 | 3330/3348/3375 | 6.783 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.02494 | 3330/3348/3375 | 6.812 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.0245 | 3330/3348/3375 | 1.033 |  |
| performance-b2-OFF- | performance | ok | False | 0.02431 | 3330/3348/3375 | — |  |
| performance-b2-SOLO-arm_cpu | performance | ok | False | 0.02426 | 3330/3348/3375 | 1.034 | host_cpu_hw |
| performance-b2-SOLO-dcgm_gpu | performance | ok | False | 0.02449 | 3330/3348/3375 | 1.033 | nvidia_gpu |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.0246 | 3330/3348/3375 | 2.001 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-hwmon_power | performance | ok | False | 0.0245 | 3330/3348/3375 | 1.033 | host_power_socket |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.02449 | 3330/3348/3375 | 5.795 | host_ib |
| performance-b2-SOLO-perf_event | performance | ok | False | 0.02464 | 3330/3348/3375 | 1.033 | arm_aarch64_imc |
| performance-b3-ALL-first | performance | ok | False | 0.02478 | 3330/3348/3375 | 6.827 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.03484 | 3330/3348/3375 | 6.803 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.03067 | 3330/3348/3375 | 3.866 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.02432 | 3330/3348/3375 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.02444 | 3330/3348/3375 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.02437 | 3330/3348/3375 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.02499 | 3330/3348/3375 | 6.676 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-arm_cpu | performance | ok | False | 0.02426 | 3330/3348/3375 | 1.034 | host_cpu_hw |
| performance-b3-SOLO-dcgm_gpu | performance | ok | False | 0.02442 | 3330/3348/3375 | 1.033 | nvidia_gpu |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.03001 | 3330/3348/3375 | 2.043 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-hwmon_power | performance | ok | False | 0.02449 | 3330/3348/3375 | 1.033 | host_power_socket |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.02657 | 3330/3348/3375 | 5.793 | host_ib |
| performance-b3-SOLO-perf_event | performance | ok | False | 0.02452 | 3330/3348/3375 | 1.033 | arm_aarch64_imc |

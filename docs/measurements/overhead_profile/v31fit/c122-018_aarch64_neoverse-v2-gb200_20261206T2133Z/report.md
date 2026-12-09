# hpcperfstatsd overhead profile — c122-018 (aarch64, Neoverse-V2)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 19.31 [19.31, 19.32] /s | 2.407 [2.211, 2.602] core-s/h | 3348 [3348, 3348] MHz | 0.04283 [0.04212, 0.04353] cores |

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 2.407 [2.211, 2.602] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 57.76 [53.07, 62.45] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.06685 [0.06621, 0.0675] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0004643 [0.0004598, 0.0004687] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.11 [0.04006, 0.18] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 2.291 [2.2, 2.382] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0 [0, 0] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.002925 [0.001991, 0.003858] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 2.435 [2.192, 2.678] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 19.79 [19.44, 20.13] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 20.73 [19.18, 22.29] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 30.22 [30.07, 30.38] MiB |
| PSS steady state (`daemon_pss_mib`) | 25.83 [25.68, 25.99] MiB |
| USS steady state (`daemon_uss_mib`) | 24.1 [23.94, 24.26] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 30.42 [30.14, 30.7] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 30.56 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 23.54 [23.38, 23.69] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.7082 [0.1814, 1.235] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | 0.1418 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | 54.31 [54.31, 54.31] MiB |
| Threads (`daemon_threads`) | 2 [2, 2] count |
| Open FDs (`daemon_fds`) | 1481 [1481, 1481] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 1300 [1300, 1300] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 19.31 [19.31, 19.32] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.04984 [0.04207, 0.0576] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 72.09 [72.07, 72.11] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 4.708e+06 [4.693e+06, 4.723e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 960.4 [960.2, 960.7] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 3425 [3414, 3436] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 3.923e+05 [3.911e+05, 3.936e+05] bytes |
| Daemon IPC (`daemon_ipc`) | NOT_MEASURED (perf stat not run or events not counted) |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | NOT_MEASURED (perf stat not run or events not counted) |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.508 [0.4751, 0.5409] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.3203 [0.3064, 0.3341] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 29.88 [29.88, 29.88] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 2.416 [1.881, 2.952] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.02058 [0.01967, 0.02148] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 48.75 [15.19, 82.31] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 1.32 [-37.41, 40.05] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 69.21 [56.09, 82.33] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -79.99 [-457.6, 297.6] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | NOT_MEASURED (no RAPL powercap or hwmon energy counters readable) |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 87.46 [49.19, 125.7] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | 0.001677 [-0.02425, 0.0276] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 0.9999 [0.9996, 1] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 0.9991 [0.9979, 1] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 7848 [-2655, 1.835e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.008691 [0.006816, 0.01057] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | -0.009534 [-0.03231, 0.01325] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_mem_job, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 1.058 | 0.6673 [0.5463, 0.7882] | 0 | 0.3905 | 0.2773 | 5.479 | 6.246 | 0.2517 | 0.3142 | 0 | 1.381e+06 | -0.0008516 | 0 | 0.00148 |  |
| ib_mad | host_ib | 0.9559 | 0.532 [0.4245, 0.6395] | 0 | 0.4239 | 0.221 | 4.374 | 4.898 | 0.5054 | 0.5054 | 0 | 4.387e+04 | 19.18 | 0 | 0.001034 |  |
| arm_cpu | host_cpu_hw | 0.7545 | 0.364 [0.2723, 0.4557] | 0 | 0.3905 | 0.1512 | 2.846 | 2.864 | 0.5168 | 0.5168 | 0 | 3.184e+06 | -0.000481 | 1296 | 9.055e-05 |  |
| dcgm_gpu | nvidia_gpu | 0.7002 | 0.2296 [0.1539, 0.3054] | 0 | 0.4706 | 0.09542 | 1.878 | 1.897 | 21.13 | 25.57 | 0 | 5.757e+04 | -0.001037 | 0 | 0.2885 |  |
| hwmon_power | host_power_socket | 0.5299 | 0.1606 [0.09093, 0.2303] | 0 | 0.3693 | 0.06673 | 1.36 | 1.367 | -0.0273 | -0.0273 | 0 | 9246 | -0.001432 | 0 | 0.0002531 |  |
| perf_event | arm_aarch64_imc | 0.4165 | 0.007418 [-0.04893, 0.06377] | 0 | 0.4091 | 0.003086 | 0.06152 | 0.04944 | -0.04813 | -0.04813 | 0 | 1.769e+04 | -0.001247 | 4 | -0.000859 |  |

Framework (NONE): 0.3471 core-s/h
Interaction residual: 0.09868 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 28.49 | 28.49 | 0.001125 |
| host_ib | 63 | 4.891 | 28.17 | 23.27 |
| host_numa | 63 | 4.093 | 4.093 | 1.571e-06 |
| nvidia_gpu | 63 | 3.98 | 3.98 | 8.302e-06 |
| host_mem | 63 | 3.643 | 3.643 | 1.603e-06 |
| host_cpu | 63 | 3.29 | 3.29 | 2.413e-06 |
| host_proc | 63 | 1.792 | 1.791 | 0 |
| host_net | 63 | 1.475 | 1.475 | 1.079e-06 |
| host_power_socket | 63 | 1.451 | 1.451 | 1.035e-05 |
| host_nfs | 63 | 0.6732 | 0.6732 | 1.587e-08 |
| host_ps | 63 | 0.2758 | 0.2757 | 2.079e-06 |
| host_vm | 63 | 0.2335 | 0.2335 | 8.667e-06 |
| host_roofline_peak | 63 | 0.1711 | 5.588 | 5.417 |
| host_block | 63 | 0.128 | 0.128 | 5.079e-07 |
| beegfs_client | 63 | 0.1081 | 0.1079 | 0 |
| host_tmpfs | 63 | 0.1034 | 0.1032 | 0 |
| host_sysv_shm | 63 | 0.03804 | 0.03801 | 1.016e-06 |
| host_vfs | 63 | 0.03017 | 0.03017 | 5.587e-06 |
| arm_aarch64_imc | 63 | 0.02757 | 0.0289 | 0.001331 |
| lustre_llite | 63 | 0.008924 | 0.008886 | 1.016e-06 |
| host_mem_job | 63 | 0.001131 | 0.001138 | 1.321e-05 |
| lustre_mdc | 63 | 0.0006039 | 0.0006019 | 6.603e-06 |
| lustre_osc | 63 | 0.0005633 | 0.0005592 | 6.603e-06 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group arm_cpu on 144 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0000 | 31 | 0.2 | 0.00 |
| ALL - NONE | 6 | 0.0000 | 62 | 0.4 | 0.00 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 2341062 | hpcperfstatsd | 2.378 | 0.18 | 2.2 | 19.31 | 0.1333 |
| 2341067 | cuda0016d0005b5 | 0 | 0 | 0 | 0 | 0 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.06343 | 3285/3348/3375 | 19.31 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.06348 | 3285/3348/3375 | 19.32 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.05264 | 3285/3348/3375 | 0.1333 |  |
| performance-b1-OFF- | performance | ok | False | 0.04294 | 3285/3348/3375 | — |  |
| performance-b1-SOLO-arm_cpu | performance | ok | False | 0.06322 | 3285/3348/3375 | 0.134 | host_cpu_hw |
| performance-b1-SOLO-dcgm_gpu | performance | ok | False | 0.05306 | 3285/3348/3375 | 0.1334 | nvidia_gpu |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.0531 | 3285/3348/3375 | 0.1334 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-hwmon_power | performance | ok | False | 0.04307 | 3285/3348/3375 | 0.1334 | host_power_socket |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.05354 | 3285/3348/3375 | 19.32 | host_ib |
| performance-b1-SOLO-perf_event | performance | ok | False | 0.05307 | 3285/3348/3375 | 0.1333 | arm_aarch64_imc |
| performance-b2-ALL-first | performance | ok | False | 0.06375 | 3285/3348/3375 | 19.31 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.06319 | 3285/3348/3375 | 19.32 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.05083 | 3285/3348/3375 | 0.1372 |  |
| performance-b2-OFF- | performance | ok | False | 0.04272 | 3285/3348/3375 | — |  |
| performance-b2-SOLO-arm_cpu | performance | ok | False | 0.06282 | 3285/3348/3375 | 0.1345 | host_cpu_hw |
| performance-b2-SOLO-dcgm_gpu | performance | ok | False | 0.05293 | 3285/3348/3375 | 0.134 | nvidia_gpu |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.05258 | 3285/3348/3375 | 0.134 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-hwmon_power | performance | ok | False | 0.05281 | 3285/3348/3375 | 0.1329 | host_power_socket |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.04316 | 3285/3348/3375 | 19.31 | host_ib |
| performance-b2-SOLO-perf_event | performance | ok | False | 0.04539 | 3285/3348/3375 | 0.1334 | arm_aarch64_imc |
| performance-b3-ALL-first | performance | ok | False | 0.06322 | 3285/3348/3375 | 19.31 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.06335 | 3285/3348/3375 | 19.32 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.06309 | 3285/3348/3375 | 9.761 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.05288 | 3285/3348/3375 | 0.1333 |  |
| performance-b3-OFF- | performance | ok | False | 0.04277 | 3285/3348/3375 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.04287 | 3285/3348/3375 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.06461 | 3285/3348/3375 | 19.32 | arm_aarch64_imc, host_power_socket, beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, nvidia_gpu, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-arm_cpu | performance | ok | False | 0.06277 | 3285/3348/3375 | 0.134 | host_cpu_hw |
| performance-b3-SOLO-dcgm_gpu | performance | ok | False | 0.04312 | 3285/3348/3375 | 0.1334 | nvidia_gpu |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.04309 | 3285/3348/3375 | 0.134 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_mem_job, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-hwmon_power | performance | ok | False | 0.05283 | 3285/3348/3375 | 0.1333 | host_power_socket |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.04554 | 3285/3348/3375 | 19.31 | host_ib |
| performance-b3-SOLO-perf_event | performance | ok | False | 0.05276 | 3285/3348/3375 | 0.1334 | arm_aarch64_imc |

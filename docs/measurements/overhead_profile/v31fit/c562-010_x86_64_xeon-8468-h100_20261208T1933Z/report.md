# hpcperfstatsd overhead profile — c562-010 (x86_64, Intel(R) Xeon(R) Platinum 8468)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 5.793 [5.79, 5.796] /s | 1.708 [1.549, 1.868] core-s/h | 3800 [3800, 3800] MHz | 0.08382 [0.07684, 0.0908] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 1.708 [1.549, 1.868] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 41 [37.19, 44.82] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.04746 [0.04304, 0.05188] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0004943 [0.0004483, 0.0005404] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.2367 [0.2066, 0.2668] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 1.477 [1.357, 1.597] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.001685 [0.001304, 0.002067] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.005132 [0.004847, 0.005417] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 2.737 [1.792, 3.681] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 12.5 [11.58, 13.42] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 15.47 [12.33, 18.6] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 29 [28.99, 29.01] MiB |
| PSS steady state (`daemon_pss_mib`) | 24.55 [24.53, 24.56] MiB |
| USS steady state (`daemon_uss_mib`) | 22.08 [22.06, 22.09] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 29.03 [28.96, 29.11] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 29.1 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 21.5 [21.48, 21.51] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.2463 [0.2013, 0.2913] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | -0.01072 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | 54.38 [54.38, 54.38] MiB |
| Threads (`daemon_threads`) | 2 [2, 2] count |
| Open FDs (`daemon_fds`) | 832 [832, 832] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 804 [804, 804] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 5.793 [5.79, 5.796] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.408 [0.3305, 0.4855] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 37.37 [37.36, 37.38] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 3.132e+06 [3.107e+06, 3.156e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 960.2 [959.9, 960.4] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 2341 [2323, 2359] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 2.61e+05 [2.589e+05, 2.63e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 1.141 [1.062, 1.22] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.1775 [0.1546, 0.2005] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.3318 [0.3071, 0.3565] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.1687 [0.1563, 0.181] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 28.74 [28.73, 28.75] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 1.1 [0.8584, 1.341] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.001835 [-0.007061, 0.01073] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 57.22 [18.75, 95.69] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 89.12 [62.32, 115.9] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 42.83 [17.49, 68.16] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -170.5 [-702.7, 361.8] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 0.2726 [-0.2509, 0.796] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 140.6 [67.52, 213.6] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.02818 [-0.2107, 0.1544] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 0.9998 [0.9983, 1.001] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 0.9766 [0.8238, 1.129] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 1.381e+04 [4044, 2.357e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.009188 [0.006966, 0.01141] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | -0.01073 [-0.1605, 0.1391] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.7957 | 0.7525 [0.6216, 0.8834] | 0.1617 | -0.1186 | 0.4387 | — | — | 0.2564 | 0.3385 | 0 | 8.146e+05 | 0.0007468 | 0 | 0.004522 |  |
| x86_perf | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr | 1.152 | 0.7114 [0.6286, 0.7941] | 0.3899 | 0.05117 | 0.4168 | — | — | 0.3858 | 0.3989 | 0 | 2.249e+06 | 0.0007584 | 804 | 0.01856 |  |
| dcgm_gpu | nvidia_gpu | 0.4473 | 0.2601 [0.2213, 0.299] | 0.1709 | 0.01631 | 0.1531 | — | — | 20.59 | 25.37 | 0 | 4.358e+04 | 0.0005682 | 0 | 0.1473 |  |
| ib_mad | host_ib, host_opa | 0.3839 | 0.2369 [0.204, 0.2698] | 0.147 | -2.476e-06 | 0.1386 | — | — | 0.2141 | 0.2232 | 0 | 2.549e+04 | 4.759 | 0 | 6.293e-05 |  |

Framework (NONE): 0.06697 core-s/h
Interaction residual: -0.3194 core-s/h — large: cite per-driver numbers as approximate

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 16.01 | 16.15 | 0.1444 |
| host_cpu | 63 | 6.101 | 6.189 | 0.08813 |
| nvidia_gpu | 63 | 3.636 | 3.678 | 0.04133 |
| host_proc | 63 | 2.206 | 2.224 | 0.01828 |
| host_ib | 63 | 1.305 | 6.242 | 4.937 |
| host_net | 63 | 1.239 | 1.248 | 0.008755 |
| intel_x86_uncore_imc_spr | 63 | 0.5589 | 0.563 | 0.004105 |
| host_nfs | 63 | 0.4861 | 0.4907 | 0.00463 |
| host_ps | 63 | 0.2593 | 0.2635 | 0.004167 |
| host_opa | 63 | 0.2229 | 0.2245 | 0.001647 |
| host_mem | 63 | 0.2092 | 0.2111 | 0.001859 |
| beegfs_client | 63 | 0.2066 | 0.2104 | 0.003749 |
| host_block | 63 | 0.1913 | 0.1961 | 0.004713 |
| host_vm | 63 | 0.1699 | 0.1717 | 0.001893 |
| host_numa | 63 | 0.1607 | 0.1621 | 0.001334 |
| host_roofline_peak | 63 | 0.1497 | 3.118 | 2.968 |
| host_tmpfs | 63 | 0.1024 | 0.1024 | 8.692e-05 |
| intel_x86_rapl | 63 | 0.05366 | 0.05413 | 0.0004914 |
| host_sysv_shm | 63 | 0.03787 | 0.03798 | 0.0001458 |
| host_vfs | 63 | 0.029 | 0.02945 | 0.0004593 |
| lustre_llite | 63 | 0.008178 | 0.008189 | 4.052e-05 |
| lustre_mdc | 63 | 0.0006562 | 0.0006576 | 2.635e-06 |
| lustre_osc | 63 | 0.0006462 | 0.0006467 | 1.841e-06 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 96 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0001 | 28 | 0.3 | 4.64 |
| ALL - NONE | 6 | 0.0001 | 38 | 0.4 | 4.54 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 595652 | hpcperfstatsd | 1.881 | 0.2601 | 1.621 | 5.798 | 1 |
| 595657 | cuda000cb80032f | 0 | 0 | 0 | 0 | 0 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.08154 | 498.3/3800/3800 | 5.798 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.08255 | 498.4/3800/3800 | 5.794 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.06776 | 494.9/3800/3800 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.07931 | 498/3800/3800 | — |  |
| performance-b1-SOLO-dcgm_gpu | performance | ok | False | 0.06785 | 498.1/3800/3800 | 1.034 | nvidia_gpu |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.06497 | 498.2/3800/3800 | 1.034 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.07141 | 483.9/3800/3800 | 5.792 | host_ib, host_opa |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.08343 | 498.5/3800/3800 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |
| performance-b2-ALL-first | performance | ok | False | 0.09092 | 498.2/3800/3800 | 5.791 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.08373 | 498.2/3800/3800 | 5.792 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.06914 | 498.3/3800/3800 | 1.033 |  |
| performance-b2-OFF- | performance | ok | False | 0.08634 | 498.3/3800/3800 | — |  |
| performance-b2-SOLO-dcgm_gpu | performance | ok | False | 0.06775 | 498.3/3800/3800 | 1.033 | nvidia_gpu |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.07043 | 479.1/3800/3800 | 1.033 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.07024 | 498.2/3800/3800 | 5.793 | host_ib, host_opa |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.08242 | 498.3/3800/3800 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |
| performance-b3-ALL-first | performance | ok | False | 0.08263 | 498.3/3800/3800 | 5.791 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.09258 | 498.1/3800/3800 | 5.792 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.08647 | 498.3/3800/3800 | 3.412 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.06719 | 498.4/3800/3800 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.08452 | 480.1/3800/3800 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.08512 | 498.3/3800/3800 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.09179 | 498.2/3800/3800 | 5.799 | beegfs_client, host_block, host_cpu, host_cpu_hw, host_ib, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, nvidia_gpu, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-dcgm_gpu | performance | ok | False | 0.07504 | 498.2/3800/3800 | 1.034 | nvidia_gpu |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.07089 | 489.7/3800/3800 | 1.034 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.07122 | 498.2/3800/3800 | 5.792 | host_ib, host_opa |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.08493 | 498.2/3800/3800 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |

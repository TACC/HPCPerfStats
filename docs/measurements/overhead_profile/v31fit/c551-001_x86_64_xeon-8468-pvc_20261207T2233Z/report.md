# hpcperfstatsd overhead profile — c551-001 (x86_64, Intel(R) Xeon(R) Platinum 8468)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 2.016 [1.959, 2.073] /s | 1.121 [1.036, 1.206] core-s/h | 3800 [3800, 3800] MHz | 0.2528 [0.2128, 0.2929] cores |

> baseline_drift — governor `performance` for OFF, NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 1.121 [1.036, 1.206] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 26.9 [24.86, 28.93] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.03113 [0.0303, 0.03196] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0003243 [0.0003156, 0.0003329] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.1467 [0.1267, 0.1667] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 0.9805 [0.9402, 1.021] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.0007413 [0.0005602, 0.0009224] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.3975 [0.3873, 0.4077] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 0.6089 [0.532, 0.6858] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 8.923 [8.703, 9.142] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 9.151 [7.889, 10.41] CPU-ms |
| CPU per send (`cost_ms_per_send`) | 3.384 CPU-ms |
| RSS steady state (`daemon_rss_mib`) | 3.717 [3.579, 3.854] MiB |
| PSS steady state (`daemon_pss_mib`) | 1.65 [1.512, 1.788] MiB |
| USS steady state (`daemon_uss_mib`) | 1.59 [1.45, 1.729] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 3.732 [3.484, 3.98] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 3.996 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 1.218 [1.079, 1.358] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.3388 [-0.1916, 0.8692] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | -0.2755 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | NOT_MEASURED (no helper process (standalone DCGM) sampled in ALL legs) |
| Threads (`daemon_threads`) | 1 [1, 1] count |
| Open FDs (`daemon_fds`) | 814 [814, 814] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 804 [804, 804] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 2.016 [1.959, 2.073] /s |
| Minor faults (`daemon_minflt_per_s`) | 3.915 [3.881, 3.948] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 39.9 [39.87, 39.93] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 3.083e+06 [2.218e+06, 3.949e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 849.7 [517.5, 1182] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 2286 [1633, 2938] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 2.569e+05 [1.848e+05, 3.291e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 1.782 [1.766, 1.798] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.08771 [0.07821, 0.09722] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.1866 [0.1702, 0.203] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.01543 [0.01465, 0.01622] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 3.311 [3.292, 3.331] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 0.9166 [0.7317, 1.101] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.02993 [-0.06064, 0.1205] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 191.5 [34.07, 348.9] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 88.87 [40.56, 137.2] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 4710 [-1.374e+04, 2.316e+04] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -123.3 [-598.4, 351.8] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 0.03787 [-0.5278, 0.6035] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 50.31 [16.68, 83.94] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.01414 [-0.2913, 0.263] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 0.9958 [0.8564, 1.135] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 0.9869 [0.8954, 1.078] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 7.095e+04 [5.546e+04, 8.645e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.009537 [0.007426, 0.01165] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | 0.1237 [-0.08624, 0.3336] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| x86_perf | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr | 0.7494 | 0.5318 [0.4731, 0.5905] | 0.2176 | 0 | 0.4747 | — | — | 0.3983 | 0.3827 | 0 | 2.341e+06 | 0.0007408 | 804 | 0.003635 |  |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.7488 | 0.4401 [0.3909, 0.4892] | 0.3088 | 0 | 0.3926 | — | — | 0.2654 | 0.3084 | 0 | 9.496e+05 | 0.3352 | 0 | 0.004256 |  |
| intel_gpu | intel_gpu | 0.3814 | 0.05141 [0.04598, 0.05684] | 0.33 | 0 | 0.04588 | — | — | 0.1412 | 0.1295 | 0 | 3.344e+04 | 0.6161 | 0 | 0.0005648 |  |
| ib_mad | host_opa | 0.2339 | 0.0113 [0.00637, 0.01623] | 0.2226 | 0 | 0.01011 | — | — | 0.02229 | 0.01969 | 0 | 1.165e+04 | -0.0001858 | 0 | 1.176e-05 |  |

Framework (NONE): 0.02576 core-s/h
Interaction residual: 0.06029 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 9.773 | 9.817 | 0.04344 |
| host_proc | 63 | 2.175 | 2.188 | 0.01316 |
| host_cpu | 63 | 1.971 | 1.983 | 0.01188 |
| lustre_osc | 63 | 1.577 | 1.584 | 0.007427 |
| lustre_llite | 63 | 0.9241 | 3.522 | 2.598 |
| intel_gpu | 63 | 0.677 | 1106 | 1105 |
| host_nfs | 63 | 0.6694 | 0.6731 | 0.003767 |
| host_net | 63 | 0.6607 | 0.6633 | 0.002612 |
| intel_x86_uncore_imc_spr | 63 | 0.3917 | 0.3932 | 0.001462 |
| host_ps | 63 | 0.164 | 0.1658 | 0.001799 |
| host_opa | 63 | 0.1519 | 0.1528 | 0.0009198 |
| host_mem | 63 | 0.1488 | 0.1496 | 0.0008535 |
| host_vm | 63 | 0.1336 | 0.1344 | 0.0007559 |
| host_numa | 63 | 0.1311 | 0.1314 | 0.0003104 |
| lustre_mdc | 63 | 0.105 | 0.1056 | 0.0006072 |
| host_roofline_peak | 63 | 0.1036 | 0.1724 | 0.06878 |
| beegfs_client | 63 | 0.0909 | 0.09172 | 0.0008233 |
| host_tmpfs | 63 | 0.08716 | 0.08758 | 0.0004356 |
| host_block | 63 | 0.07235 | 0.07246 | 0.0001086 |
| intel_x86_rapl | 63 | 0.0399 | 0.04006 | 0.0001622 |
| host_sysv_shm | 63 | 0.02499 | 0.02505 | 8.081e-05 |
| host_vfs | 63 | 0.02146 | 0.02168 | 0.0002164 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 96 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0001 | 40 | 0.4 | 1.14 |
| ALL - NONE | 6 | 0.0003 | 189 | 2.0 | 1.15 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 1285645 | hpcperfstatsd | 1.145 | 0.1201 | 1.021 | 1.943 | 1 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.1924 | 1236/3800/3800 | 1.943 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.2603 | 1242/3800/3800 | 2.058 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.3025 | 1239/3800/3800 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.2545 | 1248/3800/3800 | — |  |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.2049 | 1189/3800/3800 | 1.372 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.1975 | 1245/3800/3800 | 1.033 | host_opa |
| performance-b1-SOLO-intel_gpu | performance | ok | False | 0.2403 | 1237/3800/3800 | 1.682 | intel_gpu |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.2149 | 1258/3800/3800 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |
| performance-b2-ALL-first | performance | ok | False | 0.2893 | 1219/3800/3800 | 2.017 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.3548 | 1212/3800/3800 | 1.992 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.2026 | 1275/3800/3800 | 1.035 |  |
| performance-b2-OFF- | performance | ok | False | 0.204 | 1247/3800/3800 | — |  |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.2138 | 1251/3800/3800 | 1.341 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.2742 | 1267/3800/3800 | 1.034 | host_opa |
| performance-b2-SOLO-intel_gpu | performance | ok | False | 0.2104 | 1221/3800/3800 | 1.606 | intel_gpu |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.2787 | 1241/3800/3800 | 1.036 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |
| performance-b3-ALL-first | performance | ok | False | 0.3041 | 1277/3800/3800 | 2.033 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.2957 | 1212/3800/3800 | 2.051 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.3189 | 1259/3800/3800 | 1.6 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.2068 | 1234/3800/3800 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.2841 | 1210/3800/3800 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.2686 | 1245/3800/3800 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.2991 | 1308/3800/3800 | 1.958 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, intel_gpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.2795 | 1219/3800/3800 | 1.395 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.2489 | 1236/3800/3800 | 1.033 | host_opa |
| performance-b3-SOLO-intel_gpu | performance | ok | False | 0.1807 | 1261/3800/3800 | 1.662 | intel_gpu |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.2736 | 1209/3800/3800 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |

# hpcperfstatsd overhead profile — c512-122 (x86_64, Intel(R) Xeon(R) CPU Max 9480)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 1.715 [1.671, 1.758] /s | 1.555 [1.436, 1.674] core-s/h | 3500 [3500, 3500] MHz | 0.04399 [0.0437, 0.04429] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 1.555 [1.436, 1.674] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 37.32 [34.47, 40.18] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.0432 [0.04164, 0.04476] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0003857 [0.0003718, 0.0003996] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.1834 [0.1634, 0.2034] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 1.36 [1.29, 1.431] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.001596 [-0.0003277, 0.003519] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.004744 [0.00267, 0.006819] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 1.316 [1.295, 1.338] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 12.43 [12.29, 12.57] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 13.09 [12.9, 13.28] CPU-ms |
| CPU per send (`cost_ms_per_send`) | 5.905 [5.686, 6.124] CPU-ms |
| RSS steady state (`daemon_rss_mib`) | 4.022 [3.966, 4.079] MiB |
| PSS steady state (`daemon_pss_mib`) | 1.903 [1.852, 1.955] MiB |
| USS steady state (`daemon_uss_mib`) | 1.841 [1.79, 1.893] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 4.294 [4.204, 4.383] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 4.586 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 1.474 [1.423, 1.525] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 2.697 [2.539, 2.854] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | 0.07914 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | NOT_MEASURED (no helper process (standalone DCGM) sampled in ALL legs) |
| Threads (`daemon_threads`) | 1 [1, 1] count |
| Open FDs (`daemon_fds`) | 1036 [1036, 1036] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 1026 [1026, 1026] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 1.715 [1.671, 1.758] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.39 [0.3483, 0.4318] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 43.92 [43.9, 43.94] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 3.874e+06 [3.806e+06, 3.941e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 943.7 [942.8, 944.6] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 2847 [2799, 2894] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 3.228e+05 [3.171e+05, 3.285e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 0.8977 [0.8713, 0.9241] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.471 [0.4362, 0.5057] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.1172 [0.1112, 0.1232] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.01321 [0.01213, 0.01429] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 3.263 [3.251, 3.275] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 1.248 [0.9843, 1.512] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.004461 [0.00356, 0.005363] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 70.1 [45.77, 94.42] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 159.9 [134.1, 185.7] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 72.31 [59.37, 85.25] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -67.92 [-227.8, 91.93] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 0.07703 [-0.1075, 0.2616] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 71.29 [24.16, 118.4] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | 0.001857 [-0.007129, 0.01084] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 0.9996 [0.9987, 1] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 0.9996 [0.9989, 1] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 1.026e+04 [7175, 1.335e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.009359 [0.008454, 0.01026] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | 0.0001443 [-0.007876, 0.008165] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.9874 | 0.7629 [0.6732, 0.8527] | 0.2245 | 0 | 0.4907 | — | — | 0.2711 | 0.3349 | 0 | 1.013e+06 | 0.3181 | 0 | 0.001812 |  |
| x86_perf | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr | 1.003 | 0.6742 [0.5986, 0.7498] | 0.329 | 0 | 0.4337 | — | — | 0.4549 | 0.4614 | 0 | 2.86e+06 | 0.001667 | 1026 | 0.0004406 |  |
| ib_mad | host_opa | 0.1549 | 0.03004 [0.02662, 0.03346] | 0.1248 | 0 | 0.01935 | — | — | 0.01838 | 0.03661 | 0 | 1.165e+04 | 0.3331 | 0 | 0 |  |

Framework (NONE): 0.03447 core-s/h
Interaction residual: 0.05353 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 13.89 | 13.95 | 0.06495 |
| host_proc | 63 | 3.693 | 3.719 | 0.02621 |
| host_cpu | 63 | 3.029 | 3.049 | 0.02027 |
| lustre_osc | 63 | 2.172 | 2.193 | 0.02105 |
| intel_x86_uncore_imc_spr | 63 | 2.079 | 2.087 | 0.008589 |
| lustre_llite | 63 | 1.589 | 4.125 | 2.536 |
| host_net | 63 | 1.032 | 1.04 | 0.008359 |
| host_nfs | 63 | 0.9352 | 0.9424 | 0.007226 |
| host_opa | 63 | 0.3207 | 0.5043 | 0.1836 |
| host_ps | 63 | 0.3157 | 0.321 | 0.00528 |
| host_numa | 63 | 0.2143 | 0.2153 | 0.001065 |
| host_mem | 63 | 0.2024 | 0.2042 | 0.001787 |
| host_vm | 63 | 0.1675 | 0.1683 | 0.0008088 |
| host_roofline_peak | 63 | 0.1507 | 0.2605 | 0.1098 |
| lustre_mdc | 63 | 0.1489 | 0.1496 | 0.0007318 |
| host_tmpfs | 63 | 0.1388 | 0.1395 | 0.0007595 |
| beegfs_client | 63 | 0.1178 | 0.12 | 0.002167 |
| host_block | 63 | 0.07504 | 0.07624 | 0.001194 |
| host_vfs | 63 | 0.0405 | 0.04055 | 4.754e-05 |
| host_sysv_shm | 63 | 0.03735 | 0.03771 | 0.0003787 |
| intel_x86_rapl | 63 | 0.02736 | 0.02751 | 0.0001653 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 112 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0001 | 45 | 0.4 | 2.16 |
| ALL - NONE | 6 | 0.0002 | 56 | 0.5 | 2.74 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 534372 | hpcperfstatsd | 1.53 | 0.18 | 1.34 | 1.749 | 0.9894 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.04891 | 2052/3500/3500 | 1.749 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.04902 | 2052/3500/3500 | 1.773 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.03708 | 2068/3500/3500 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.04413 | 2079/3500/3500 | — |  |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.03851 | 2076/3500/3500 | 1.347 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.03701 | 2090/3500/3500 | 1.367 | host_opa |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.04836 | 1987/3500/3500 | 1.035 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |
| performance-b2-ALL-first | performance | ok | False | 0.04869 | 2086/3500/3500 | 1.689 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.04769 | 2030/3500/3500 | 1.694 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.03795 | 2087/3500/3500 | 1.034 |  |
| performance-b2-OFF- | performance | ok | False | 0.04427 | 2086/3500/3500 | — |  |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.03721 | 2036/3500/3500 | 1.351 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.03762 | 2046/3500/3500 | 1.367 | host_opa |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.04817 | 2076/3500/3500 | 1.037 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |
| performance-b3-ALL-first | performance | ok | False | 0.04906 | 2097/3500/3500 | 1.696 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.04735 | 2057/3500/3500 | 1.686 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.04848 | 2078/3500/3500 | 1.345 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.03828 | 2054/3500/3500 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.04368 | 2072/3500/3500 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.0439 | 2110/3500/3500 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.04925 | 2087/3500/3500 | 1.691 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.03722 | 2031/3500/3500 | 1.357 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.0367 | 2048/3500/3500 | 1.367 | host_opa |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.04814 | 2082/3500/3500 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_spr |

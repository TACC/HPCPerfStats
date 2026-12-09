# hpcperfstatsd overhead profile — c492-081 (x86_64, Intel(R) Xeon(R) Platinum 8160 CPU @ 2.10GHz)

## Headline: daemon wakeups/s and CPU per governor

Wakeups/s (voluntary + nonvoluntary context switches of every daemon thread) does not depend on the governor; core-s/h does (finding 18), so it is only comparable under the same governor.

| Governor | Daemon wakeups/s (ALL) | Daemon CPU core-s/h (ALL) | Clock p50 MHz (ALL) | Node busy cores (OFF) |
| --- | --- | --- | --- | --- |
| performance | 1.443 [1.233, 1.654] /s | 0.8412 [0.7785, 0.9039] core-s/h | 3700 [3700, 3700] MHz | 0.02371 [0.02335, 0.02407] cores |

> baseline_drift — governor `performance` for NONE: comparisons involving them are not citable.

## Headline metrics — governor `performance`

| Metric | Value |
| --- | --- |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_h`) | 0.8412 [0.7785, 0.9039] core-s/h |
| Daemon CPU (ALL) (`daemon_cpu_core_s_per_day`) | 20.19 [18.68, 21.69] core-s/day |
| Daemon CPU, % of one core (`daemon_cpu_pct_one_core`) | 0.02337 [0.02302, 0.02371] % |
| Daemon CPU, % of node capacity (`daemon_cpu_pct_node`) | 0.0004868 [0.0004797, 0.000494] % |
| Daemon user CPU (`daemon_user_s_per_h`) | 0.1667 [0.1367, 0.1967] s/h |
| Daemon system CPU (`daemon_system_s_per_h`) | 0.6767 [0.6467, 0.7067] s/h |
| 1 s CPU p50 (`daemon_cpu_1s_p50_pct`) | 0.002181 [0.002148, 0.002214] % of one core |
| 1 s CPU p95 (`daemon_cpu_1s_p95_pct`) | 0.004434 [0.004162, 0.004705] % of one core |
| 1 s CPU max (`daemon_cpu_1s_max_pct`) | 0.7974 [0.7757, 0.8192] % of one core |
| CPU per fast-tier sample (`cost_ms_per_fast_sample`) | 6.254 [6.156, 6.352] CPU-ms |
| CPU per full-tier sample (`cost_ms_per_full_sample`) | 7.85 [7.65, 8.049] CPU-ms |
| CPU per send (`cost_ms_per_send`) | NOT_MEASURED (ms_per_send not available in ALL legs) |
| RSS steady state (`daemon_rss_mib`) | 3.42 [3.402, 3.438] MiB |
| PSS steady state (`daemon_pss_mib`) | 1.29 [1.284, 1.295] MiB |
| USS steady state (`daemon_uss_mib`) | 1.223 [1.218, 1.228] MiB |
| VmHWM (`daemon_vmhwm_mib`) | 3.458 [3.402, 3.515] MiB |
| RSS peak (max over ALL legs) (`daemon_rss_peak_mib`) | 3.504 MiB |
| RssAnon (heap) steady state (`daemon_rss_anon_mib`) | 0.8481 [0.8427, 0.8534] MiB |
| RSS growth within a leg (`daemon_rss_slope_mib_per_h`) | 0.5847 [0.554, 0.6153] MiB/h |
| RSS change, first to last ALL leg (`daemon_rss_run_growth_mib`) | 0.01495 MiB |
| Helper process RSS (ALL) (`helper_rss_mib`) | NOT_MEASURED (no helper process (standalone DCGM) sampled in ALL legs) |
| Threads (`daemon_threads`) | 1 [1, 1] count |
| Open FDs (`daemon_fds`) | 422 [422, 422] count |
| perf_event FDs held (`daemon_perf_event_fds`) | 412 [412, 412] count |
| Context switches (vol+invol) (`daemon_wakeups_per_s`) | 1.443 [1.233, 1.654] /s |
| Minor faults (`daemon_minflt_per_s`) | 0.08611 [0.07472, 0.0975] /s |
| Major faults (`daemon_majflt_per_s`) | 0 [0, 0] /s |
| Block read (`daemon_read_bytes_per_h`) | 0 [0, 0] bytes/h |
| Block write (`daemon_write_bytes_per_h`) | 0 [0, 0] bytes/h |
| Read+write syscalls (`daemon_syscalls_per_s`) | 20.93 [20.93, 20.93] /s |
| Broker bytes sent (acked) (`broker_bytes_acked_per_h`) | 1.822e+06 [1.821e+06, 1.824e+06] bytes/h |
| Broker bytes received (`broker_bytes_received_per_h`) | 960 [960, 960] bytes/h |
| Broker segments out (`broker_segs_out_per_h`) | 1434 [1432, 1436] segments/h |
| Broker bytes per send (`broker_bytes_per_send`) | 1.519e+05 [1.517e+05, 1.52e+05] bytes |
| Daemon IPC (`daemon_ipc`) | 1.032 [1.001, 1.064] instructions/cycle |
| Daemon cache-miss ratio (`daemon_cache_miss_ratio`) | 0.1812 [0.1392, 0.2231] ratio |
| Startup wall time to Enabled types (`startup_wall_s`) | 0.09816 [0.0926, 0.1037] s |
| Startup CPU above steady state (`startup_cpu_s`) | 0.008037 [0.007318, 0.008757] CPU-s |
| Startup peak RSS (`startup_peak_rss_mib`) | 3.135 [3.119, 3.15] MiB |
| Daemon CPU under full FWQ load (`daemon_cpu_core_s_per_h_under_load`) | 0.7851 [0.6166, 0.9537] core-s/h |
| Node busy CPU, ALL − OFF (`node_busy_cores_delta`) | 0.001843 [0.001311, 0.002376] cores |
| Interrupts, ALL − OFF (`node_irq_per_s_delta`) | 71.99 [40.28, 103.7] /s |
| Softirqs, ALL − OFF (`node_softirq_per_s_delta`) | 63.29 [47.73, 78.86] /s |
| Node context switches, ALL − OFF (`node_ctxt_per_s_delta`) | 75.43 [52.05, 98.82] /s |
| PSI cpu some avg10, ALL − OFF (`node_psi_cpu_some_avg10_delta`) | NOT_MEASURED (PSI not available (kernel without CONFIG_PSI or psi=0)) |
| Node memory used, ALL − OFF (`node_mem_used_mib_delta`) | -61.75 [-248.5, 125] MiB |
| Package+DRAM power, ALL − OFF (`node_power_w_delta`) | 0.448 [-0.6853, 1.581] W |
| Harness self-cost (sampler) (`harness_cpu_s_per_h`) | 36.9 [8.742, 65.06] core-s/h |
| FWQ mean slowdown, ALL vs OFF (`fwq_mean_slowdown_pct`) | -0.01783 [-0.04827, 0.01261] % |
| FWQ p99 quantum, ALL / OFF (`fwq_p99_ratio`) | 0.9998 [0.9994, 1] ratio |
| FWQ p99.9 quantum, ALL / OFF (`fwq_p999_ratio`) | 0.9998 [0.9993, 1] ratio |
| FWQ max detour (ALL) (`fwq_max_detour_us`) | 7199 [3759, 1.064e+04] µs |
| FWQ quanta above OFF p99 (ALL) (`fwq_frac_above_off_p99`) | 0.008152 [0.006455, 0.009849] fraction |
| FWQ mean slowdown, NONE vs OFF (`fwq_none_slowdown_pct`) | 4.978e-05 [-0.02679, 0.02689] % |
| GPU-side interference (`gpu_interference`) | NOT_MEASURED (out of scope (CPU-only study)) |

## Per-driver cost (SOLO − NONE, paired within block) — governor `performance`

Node core-s/h = daemon CPU + interrupt time + helper processes the group causes (CPU counter rotation, standalone DCGM); cite it, not daemon CPU alone.

| Driver group | Types | Node core-s/h | Daemon CPU core-s/h [95% CI] | Interrupt Δ core-s/h | Helper Δ core-s/h | Share of ALL | ms/fast | ms/full | USS Δ MiB | RSS Δ MiB | Helper RSS Δ MiB | Broker Δ B/h | Wakeups Δ/s | perf FDs Δ | Init Δ CPU-s | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| filesystem | beegfs_client, host_block, host_cpu, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm, lustre_llite, lustre_mdc, lustre_osc | 0.6465 | 0.5405 [0.4761, 0.6049] | 0.106 | 0 | 0.6427 | — | — | 0.1837 | 0.2618 | 0 | 6.28e+05 | 0.4346 | 0 | 0.005627 |  |
| x86_perf | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx | 0.1907 | 0.1784 [0.1351, 0.2217] | 0.01224 | 0 | 0.2123 | — | — | 0.2622 | 0.2648 | 0 | 1.17e+06 | 0.000185 | 412 | 1.172e-05 |  |
| ib_mad | host_opa | 0.1725 | 0.007191 [-0.02257, 0.03695] | 0.1653 | 0 | 0.00871 | — | — | 0.02082 | 0.03124 | 0 | 1.379e+04 | -9.642e-06 | 0 | 0 |  |

Framework (NONE): 0.09883 core-s/h
Interaction residual: 0.01631 core-s/h

Groups include each type's incidental /proc reads (decision 11). Bursts that coincide with a sample are counted as that sample, so CPU per send covers only unaligned sends.

## Instrumented collector profile

> instrumented build (--enable-metric-profiler), not production; ranks collector types for diagnosis only and never feeds a headline number

Cycles: 63

| Type | Calls | CPU ms/call | Wall ms/call | Wait ms/call |
| --- | --- | --- | --- | --- |
| host_cpu_hw | 63 | 3.61 | 3.631 | 0.02132 |
| host_proc | 63 | 1.719 | 1.734 | 0.01516 |
| lustre_osc | 63 | 1.342 | 1.353 | 0.01112 |
| host_net | 63 | 1.135 | 1.143 | 0.00776 |
| lustre_llite | 63 | 1.094 | 1.631 | 0.5375 |
| host_cpu | 63 | 0.8551 | 0.8634 | 0.008323 |
| host_nfs | 63 | 0.646 | 0.6501 | 0.004102 |
| beegfs_client | 63 | 0.2247 | 0.2289 | 0.004196 |
| intel_x86_uncore_imc_skx | 63 | 0.2006 | 0.2019 | 0.001295 |
| host_opa | 63 | 0.1519 | 0.1524 | 0.0005458 |
| host_mem | 63 | 0.1481 | 0.1497 | 0.001632 |
| host_vm | 63 | 0.1208 | 0.1219 | 0.001114 |
| lustre_mdc | 63 | 0.1129 | 0.1145 | 0.001576 |
| host_ps | 63 | 0.1072 | 0.1077 | 0.0005239 |
| host_numa | 63 | 0.1042 | 0.1051 | 0.0008748 |
| host_tmpfs | 63 | 0.1017 | 0.1023 | 0.0006935 |
| host_roofline_peak | 63 | 0.08991 | 0.1624 | 0.07254 |
| host_block | 63 | 0.07642 | 0.07683 | 0.0008303 |
| intel_x86_rapl | 63 | 0.0322 | 0.03225 | 8.157e-05 |
| host_sysv_shm | 63 | 0.02111 | 0.02123 | 0.0001395 |
| host_vfs | 63 | 0.02046 | 0.02048 | 1.621e-05 |

## CPU counter rotation (kernel multiplexing, node interrupt cost)

Group x86_perf on 48 CPUs, minus the same block's NONE leg. Charged to interrupt time on every core, not to the daemon.

| Pairing | n | Interrupt cores | Interrupts/s | Per CPU /s | us per interrupt |
| --- | --- | --- | --- | --- | --- |
| SOLO - NONE | 3 | 0.0000 | 3 | 0.1 | 2.82 |
| ALL - NONE | 6 | 0.0001 | 21 | 0.4 | 3.25 |

## Daemon threads (hottest, first usable ALL leg) — governor `performance`

Leg performance-b1-ALL-first. Embedded DCGM/NVML workers inherit the daemon's name; match a tid to its library with `gdb -p PID -batch -ex 'thread apply all bt'`. Active = share of 1 s windows with run time > 0 (steady loop ~1, burst small); — = not in this harness version's raw samples.

| tid | comm | core-s/h | user s/h | system s/h | wakeups/s | active |
| --- | --- | --- | --- | --- | --- | --- |
| 653702 | hpcperfstatsd | 0.8561 | 0.16 | 0.7 | 1.302 | 1 |

## Legs

| Leg | Governor | Status | Contaminated | Node busy cores | Clock MHz min/p50/max | Wakeups/s | Verified types |
| --- | --- | --- | --- | --- | --- | --- | --- |
| performance-b1-ALL-first | performance | ok | False | 0.02598 | 998.8/3700/3700 | 1.302 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-ALL-second | performance | ok | False | 0.0252 | 998.9/3700/3700 | 1.661 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-NONE- | performance | ok | False | 0.0201 | 999.2/3700/3700 | 1.033 |  |
| performance-b1-OFF- | performance | ok | False | 0.02388 | 999.2/3700/3700 | — |  |
| performance-b1-SOLO-filesystem | performance | ok | False | 0.02031 | 999/3700/3700 | 1.66 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b1-SOLO-ib_mad | performance | ok | False | 0.02037 | 999/3700/3700 | 1.033 | host_opa |
| performance-b1-SOLO-x86_perf | performance | ok | False | 0.02491 | 998.9/3700/3700 | 1.033 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx |
| performance-b2-ALL-first | performance | ok | False | 0.02596 | 998.7/3700/3700 | 1.307 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-ALL-second | performance | ok | False | 0.02519 | 999/3700/3700 | 1.399 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-NONE- | performance | ok | False | 0.02024 | 999.2/3700/3700 | 1.033 |  |
| performance-b2-OFF- | performance | ok | False | 0.02395 | 999.2/3700/3700 | — |  |
| performance-b2-SOLO-filesystem | performance | ok | False | 0.02109 | 998.7/3700/3700 | 1.358 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b2-SOLO-ib_mad | performance | ok | False | 0.02073 | 998.7/3700/3700 | 1.033 | host_opa |
| performance-b2-SOLO-x86_perf | performance | ok | False | 0.02503 | 998.7/3700/3700 | 1.033 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx |
| performance-b3-ALL-first | performance | ok | False | 0.02555 | 998.9/3700/3700 | 1.285 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-ALL-second | performance | ok | False | 0.02546 | 998.6/3700/3700 | 1.706 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-CADENCE-60.0 | performance | ok | False | 0.0252 | 999.2/3700/3700 | 1.208 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-NONE- | performance | ok | False | 0.02061 | 998.5/3700/3700 | 1.033 |  |
| performance-b3-OFF- | performance | ok | False | 0.02323 | 999.2/3700/3700 | — |  |
| performance-b3-OFF-end | performance | ok | False | 0.02379 | 998.9/3700/3700 | — |  |
| performance-b3-PROFILE- | performance | ok | False | 0.02572 | 998.9/3700/3700 | 1.609 | beegfs_client, host_block, host_cpu, host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_opa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-filesystem | performance | ok | False | 0.02079 | 998.7/3700/3700 | 1.386 | beegfs_client, host_block, host_cpu, lustre_llite, lustre_mdc, lustre_osc, host_mem, host_net, host_nfs, host_numa, host_proc, host_ps, host_roofline_peak, host_sysv_shm, host_tmpfs, host_vfs, host_vm |
| performance-b3-SOLO-ib_mad | performance | ok | False | 0.02111 | 999.1/3700/3700 | 1.033 | host_opa |
| performance-b3-SOLO-x86_perf | performance | ok | False | 0.02471 | 998.9/3700/3700 | 1.034 | host_cpu_hw, intel_x86_rapl, intel_x86_uncore_imc_skx |

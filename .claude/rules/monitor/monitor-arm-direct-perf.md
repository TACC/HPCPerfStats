---
paths:
  - "monitor/src/arm_core_perf*"
  - "monitor/src/arm_core_perf*/**"
  - "monitor/src/arm_core_perf.*"
  - "monitor/src/arm_imc*"
  - "monitor/src/arm_imc*/**"
  - "monitor/src/cpu_counter_metrics.c"
  - "monitor/src/cpu_counter_metrics_arm_*"
  - "monitor/src/cpu_counter_metrics_arm_*/**"
  - "monitor/src/perf_util*"
  - "monitor/src/perf_util*/**"
  - "monitor/src/perf_util.*"
---
# Monitor: Grace direct perf (aarch64 `arm` backend)

Grace / aarch64 direct perf_event readers (perf_util, arm_core_perf, arm_imc SCF) - scaled reads, never pinned, sysfs names first, D1 keys and widths; perf_util is shared with the x86 readers

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Since 3.1 (cpu-precision Phase 1) aarch64 builds no LIKWID (and since Phases 2+3 no
architecture does; x86 readers: `.claude/rules/monitor/monitor-x86-direct-perf.md`, which applies laws 1-4 and 9-11
below to Intel / AMD). The `arm` CPU backend
(`MONITOR_CPU_BACKEND_ARM`, aarch64 `auto`) keeps `/proc/stat` util and the cpufreq clock
(`.claude/rules/monitor/monitor-dcgm-integration.md`) and reads every Grace hardware counter by direct
`perf_event_open`. The retired LIKWID overlay (`MONITOR_CPU_LIKWID_OVERLAY`,
`cpu_counter_metrics_likwid_overlay*`, CYC+INS eventset, SCF-in-group, PENDING attach,
`HPCPERFSTATS_LIKWID_GRACE_SCF`) must not come back.

## Modules

| Module | Role |
| --- | --- |
| `perf_util.{c,h}` | Portable helpers shared with `x86_core_perf` / `x86_uncore_perf` / `x86_rapl`: open (`pid -1`, `CLOEXEC`), raw/sysfs attrs, per-boot PMU `type`, `cpumask` first CPU, scaled read, `perf_open_sentinel`. Builds and unit-tests on every host; a change here is multi-arch. |
| `arm_core_perf.{c,h}` | `host_cpu_hw` core events: nine per CPU: always-on events one fd each, rotated events one perf group each (`perf_util_rotate`), on the `armv8_pmuv3*` PMU type from sysfs. Opened at begin / SIGHUP, and on a holder budget change (x86 law 3). |
| `arm_imc.c`, `arm_imc_scf.{c,h}` | `arm_aarch64_imc`: one `scf<N>` device per `nvidia_scf_pmu_<N>`, `cmem_rd_data` + `cmem_wr_total_bytes` on that PMU's `cpumask` CPU; perf `dmc`/`imc` scan as fallback. |
| `cpu_counter_metrics_arm_publish.{c,h}` | `publish_arm_measured_stats`: maps core lifetimes to schema keys. |

## Laws

1. Scaled reads only. Every counter uses `read_format = PERF_FORMAT_TOTAL_TIME_ENABLED |
   PERF_FORMAT_TOTAL_TIME_RUNNING` and goes through `perf_read_scaled` /
   `perf_scale_sample` (delta = Δvalue x Δenabled / Δrunning; first sample seeds; Δrunning
   0 adds 0; a drop re-seeds). `nvidia-powerd` holds ~22 core-PMU fds per CPU on GB200 / GH200,
   so unscaled counts read low by the time-sharing factor (finding #5; the reason LIKWID was
   dropped). Measured 3.0 -> 3.1 step: about 3.3x (3.2-3.5x) on GB200 with `nvidia-powerd`
   (c122-018); GH200 / Grace-Grace not measured. The scaled 3.1 counts match `perf stat` and
   the GEMM FLOP-per-op ceiling within ~1-2% at 17% counter time (Phase 1 canary,
   `scripts/canary_counter_check.sh`). Never document a fleet-wide factor.
2. Never `pinned` or `exclusive`. The PMU is shared with `nvidia-powerd`; the kernel
   multiplexes against it. The monitor's own set follows x86 law 2: a set that does not fit the
   6 general counters at the default mux interval is rotated by the monitor in perf groups. In
   the packaged `full`, cycles (own counter) and INS are always on and the other 7 events
   rotate in 2 groups, with FP_FIXED and FP_SCALE in one group. When a holder alone overflows
   the counters (GB200 `nvidia-powerd`, about 22 events per CPU), the kernel's rotation is the
   holder's: no budget re-plan, and `full` keeps the scaled estimate. A holder in `full` never
   re-plans (x86 law 3); the ENTER WARN names the counter time lost.
   Self-rotation replaces D5's "no explicit rotation".
3. Names from sysfs first. Core events resolve as: sysfs `events/<name>` -> MIDR-keyed raw
   table in `arm_core_perf.c` (one row: Neoverse V2 `0x410fd4f0`: `fp_dp_spec 0x801C`,
   `fp_sp_spec 0x8018`, `fp_hp_spec 0x8014`, `fp_fixed_ops_spec 0x80C1`,
   `fp_scale_ops_spec 0x80C0`, `ase_sve_int8_spec 0x80E3`, `ase_sve_int16_spec 0x80E7`) -> skip with one
   journal line naming the MIDR. A new core (Vera, ...) needs a row verified on that
   hardware; never guess codes. SCF events come only from the PMU's own `events/` files.
4. PMU `type` is per boot. Read `<pmu>/type` every begin (Horizon 25/15, Vista 24/16,
   c642-041 38); never hard-code. Socket number = `<N>` of `nvidia_scf_pmu_<N>`, never the type.
   Enumerate what exists: 1 SCF PMU on GH200, 2 on GB200 / Grace-Grace.
5. Late SCF binding re-scans (O17). No SCF and no dmc/imc PMU at begin -> `ARM_IMC_MODE_RESCAN`:
   the type stays enabled with 0 devices and re-scans (one `opendir`) every
   `ARM_IMC_SCF_RESCAN_TICKS` ticks; attach logs once. No begin-order dependency on
   `host_cpu_hw` (every direct-perf reader owns its fds).
6. Keys and widths (D1, O11).
   - New keys are `E,W=64` lifetimes: `arm_fp_dp_spec`, `arm_fp_sp_spec`, `arm_fp_hp_spec`
     (FP instructions by precision, all vector widths) and `cpu_clock_est_cycles`.
   - `arm_est_flops` = FIXED + SCALE lifetimes (measured FLOPs), published only when both are
     open; INT8 / INT16 are never folded in.
   - Shared `W=48` keys (`instr_retired`, `aperf`, `mperf`, `arm_int8_ops`, `arm_int16_ops`)
     carry the lifetime modulo 2^48 so consumer wrap logic and `WRAP48_EVENTS` stay valid.
   - `fp_arith_inst_retired_*` emit `NOT_PRESENT` on Grace (Intel names).
7. Measured cycles overwrite fail-soft (O16). `aperf`, `mperf`, `cpu_clock_est_cycles` keep
   the util x freq estimate unless the CYC event measured this interval and its lifetime > 0;
   then all three carry measured cycles. Any other key whose event is not open or did not
   measure emits its sentinel (law 9).
8. No synthetic instr / FLOPs (O15). `publish_arm_cpu_stats` never emits `instr_retired`,
   `fp_arith_inst_retired_*` or `arm_est_flops`; only the measured reader does
   (`test_publish_never_synthesizes_instr_or_flops`). `arm_dram_bw_bytes` (util x freq) stays as
   the second DRAM source (user decision 2026-11-03).
9. Fail soft, never fail closed: the key emits its sentinel. A missing PMU or failed open
   logs once per event (not per CPU) and that key emits its value sentinel instead of a value
   (`.claude/rules/monitor/monitor-value-sentinel-contract.md`; catalog `src/stats_sentinel.h`); `host_cpu_hw` util
   keeps publishing. Open errno maps through `perf_open_sentinel`: `EACCES`/`EPERM`
   `PERMISSION_DENIED`, `ENOENT`/`EINVAL`/`EOPNOTSUPP` (and an event with no sysfs name or MIDR
   row) `NOT_PRESENT`, `EBUSY` `PMU_BUSY`. Each read reports its status through
   `perf_read_scaled`'s out-param: a failed read is `READ_FAILED` (prev kept, so the next delta
   spans the gap), `Δrunning == 0` with `Δenabled > 0` is `NOT_SCHEDULED`, a re-seed is
   `COUNTER_RESET`, and partial multiplexing stays a scaled value with no sentinel. The software
   lifetime never decreases. `dram_chan*` is `NOT_BUILT`; x86 keys are `NOT_PRESENT`. Opens
   happen at begin / SIGHUP, never in collect; collect is one bounded `read` per open fd
   (`.claude/rules/monitor/monitor-jitter-and-fidelity-priority.md`). The unit's `LimitNOFILE` covers ~1,300 fds.
11. PMU sharing keys (D6, 3.1 Phase 1b; the version stays 3.1). Every PMU-backed Grace row publishes counter time lifetimes
    computed from the scaled read's own Δenabled / Δrunning (`perf_times`), never from
    process names or extra syscalls: `host_cpu_hw` `pmu_enabled_time`, `pmu_running_time` and
    `pmu_solo_running_time`; `arm_aarch64_imc` `pmu_enabled_time` and `pmu_running_time`
    (`E,W=64,U=ns`). They are counters, not a percent gauge, because ingest sums `host_cpu_hw`
    rows across CPUs. Solo time uses the MIDR row's `gp_counters` (Neoverse V2: 6) and treats
    `cpu_cycles` (0x11) as running on the dedicated cycle counter; a core without a verified row
    publishes no solo key (never a guessed baseline). With self-rotation the monitor's active
    set fits the 6 counters, so its solo share is 1. The measured 75.3% running / 3.2% outside
    on quiet Vista and 20.5% / 73.6% on Horizon GB200 with `nvidia-powerd` (2026-11-14,
    `canary_counter_check.sh --sharing-only`) are the kernel-rotated nine-event set. Only an
    outside share clearly above ~3% means another PMU user. Tests: `test_sharing_*` in
    `test_arm_core_perf.c`, `test_scale_sample_reports_times`, `test_scf_sharing_times`,
    `test_publish_sharing_keys`.
10. Tests use the fake perf layer. `tests/test_fake_perf.{c,h}` (TMPDIR sysfs tree + pipe
    fds) drive `test_perf_util`, `test_arm_core_perf`, `test_arm_imc_scf` and
    `test_cpu_counter_arm_publish` on every host; aarch64 still needs the `arm` backend build
    (`.claude/rules/monitor/monitor-dual-verify-cross-and-static.md`). Validator key lists live in
    `scripts/lib/papi_shm_validate.py`; W=48 wrap is width-aware in
    `scripts/lib/cross_sample_validate.py`.
12. Grace `cpu_counter_mode`. Every mode opens all nine resolved events, and none is
    `DISABLED`. `reduced` keeps `cpu_cycles`, `inst_retired`, `fp_fixed_ops_spec`,
    `fp_scale_ops_spec` always on and rotates the other five in 2 groups. `full` keeps
    `cpu_cycles` and `inst_retired` always on and rotates the other seven in 2 groups, FIXED
    and SCALE together. `auto` uses the x86 rule on the `armv8_pmuv3_*` PMU's
    `perf_event_mux_interval_ms`; unreadable gives `reduced` with one WARN. No conf line means
    `auto`, which is `reduced` at the stock interval; only the packaged aarch64 file's explicit
    `full` keeps nine events. The banner prints the resolved mode. Begin logs
    `arm_core_perf: cpu_counter_mode=...`. The same contention verdict applies (`perf_util_contention`,
    the `pmu_contention_*` conf keys; the cycle counter is excluded from the general ratio; the
    FLOP set is FIXED + SCALE), and `arm_est_flops`
    publishes `-13` while gated in `reduced`; it is never gated in `full`.

## Overlap

- `.claude/rules/monitor/monitor-dcgm-integration.md` - Grace util / cpufreq clock, `host_power_socket`, GPU path.
- `.claude/rules/monitor/monitor-x86-direct-perf.md` - Intel / AMD direct perf readers on the same `perf_util`; not built on aarch64.
- `.claude/rules/monitor/monitor-overhead-measurement.md` - `arm_aarch64_imc` is its own `perf_event` group on 3.1 builds.
- `.claude/rules/monitor/monitor-shm-message-correctness.md` - Grace key checks in `papi_shm_validate.py`.
- `.claude/rules/monitor/monitor-emitted-variable-naming.md`, `.claude/rules/monitor/monitor-schema-keys-headers.md` - key names and `E,W=` tokens.
- `.claude/rules/monitor/monitor-consumer-schema-migration.md` - the 3.1 Grace rate step (`monitor/docs/reference/legacy-formats.md`, O9).

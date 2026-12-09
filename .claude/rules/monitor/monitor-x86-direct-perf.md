---
paths:
  - "monitor/configure.ac"
  - "monitor/src/amd64_rapl.c"
  - "monitor/src/amd_cpuid_match*"
  - "monitor/src/amd_cpuid_match*/**"
  - "monitor/src/amd_cpuid_match.*"
  - "monitor/src/amd_processor*"
  - "monitor/src/amd_processor*/**"
  - "monitor/src/amd_processor.*"
  - "monitor/src/amd_x86_uncore_df*"
  - "monitor/src/amd_x86_uncore_df*/**"
  - "monitor/src/amd_x86_uncore_df.*"
  - "monitor/src/cpu_counter_metrics.c"
  - "monitor/src/cpu_counter_metrics.h"
  - "monitor/src/cpu_counter_metrics_x86_publish*"
  - "monitor/src/cpu_counter_metrics_x86_publish*/**"
  - "monitor/src/cpu_counter_metrics_x86_publish.*"
  - "monitor/src/cpuid.*"
  - "monitor/src/cpuid.*/**"
  - "monitor/src/intel_*/**/*_imc*"
  - "monitor/src/intel_*/**/*_imc*/**"
  - "monitor/src/intel_*_imc*"
  - "monitor/src/intel_*_imc*/**"
  - "monitor/src/intel_*_imc.*"
  - "monitor/src/intel_cpuid_match*"
  - "monitor/src/intel_cpuid_match*/**"
  - "monitor/src/intel_cpuid_match.*"
  - "monitor/src/intel_rapl.c"
  - "monitor/src/rapl_powercap*"
  - "monitor/src/rapl_powercap*/**"
  - "monitor/src/rapl_powercap.*"
  - "monitor/src/stats_registry.c"
  - "monitor/src/x86_core_perf*"
  - "monitor/src/x86_core_perf*/**"
  - "monitor/src/x86_core_perf.*"
  - "monitor/src/x86_rapl*"
  - "monitor/src/x86_rapl*/**"
  - "monitor/src/x86_rapl.*"
  - "monitor/src/x86_uncore_perf*"
  - "monitor/src/x86_uncore_perf*/**"
  - "monitor/src/x86_uncore_perf.*"
---
# Monitor: x86 direct perf (Intel + AMD EPYC)

Intel / AMD x86 direct perf_event readers (x86_core_perf, x86_uncore_perf, x86_rapl) - no LIKWID, no MSR, scaled reads, never pinned, verified event rows only, sentinels, D6 sharing keys

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Since 3.1 Phases 2+3 (cpu-precision plan, D5 / D19 / D20) the monitor links no LIKWID on any
architecture. x86 core, uncore and RAPL counters are read by direct `perf_event_open` on the
shared `perf_util` helper, the same model as Grace (`.claude/rules/monitor/monitor-arm-direct-perf.md`, whose laws
1-4 and 9-11 this rule applies to x86). LIKWID (`likwid_*`, `cpu_counter_metrics_likwid_begin*`,
`HPMinit` / `setupCounters` re-arm, `LIKWID_FORCE`, `HPCPERFSTATS_LIKWID_ACCESS`, PWR* eventsets,
`--with-cpu-counter-backend=likwid`) must not come back. `docs/history/likwid-migration.md` is history only.

## Modules

| Module | Role |
| --- | --- |
| `x86_core_perf.{c,h}` | `host_cpu_hw` core events: one fd per event per CPU on the sysfs `cpu` PMU (no groups). Class from `processor_t`; generic `instructions` / `cpu-cycles` / `ref-cycles` from sysfs (else `PERF_TYPE_HARDWARE`), every other event from a per-class raw row (`config = umask << 8 \| event`); `x86_core_perf_resolve_mode` turns `auto` into `reduced` or `full`, and only the mode's row events open (the banner reads an archived `fit` as `reduced`; a conf `fit` logs one WARN and runs `reduced`). Software lifetimes that only grow; D6 time sums. |
| `cpu_counter_metrics_x86_publish.{c,h}` | `publish_x86_measured_stats`: lifetime -> key table (one event may feed two keys; `full_only` keys `DISABLED` in `reduced`), weighted `fp_ops_retired`, Zen5 `amd_fp_dp_ops` = packed + scalar double, D6 `pmu_*` keys. |
| `cpu_counter_metrics.c` (x86 branch) | begin = `x86_core_perf_begin` (startup / SIGHUP), collect = `x86_core_perf_collect_cpu` + publish, then `stats_set_missing_all(NOT_PRESENT)`. |
| `x86_uncore_perf.{c,h}` | Intel IMC (`uncore_imc_<N>` -> `mbox<N>`, ICX `mdev<N>`), SPR / EMR HBM (`uncore_hbm_<N>` -> `hbm<N>`), AMD DF (`amd_df` -> `chan<N>`), AMD UMC (`amd_umc_<N>` -> `chan<N>`). Per-generation profiles; sysfs `events/` names first, else verified raw `event` / `umask` placed through the PMU's `format/` files (multi-range fields included). One fd per (event, cpumask CPU); the row sums every cpumask CPU. |
| `intel_{skx,icx,spr,emr,gnr,srf}_imc.c`, `amd_x86_uncore_df.c` | Thin collectors: `x86_uncore_perf_begin` with the CPUID match, `x86_uncore_perf_collect`. |
| `x86_rapl.{c,h}`, `rapl_powercap.{c,h}` | Per-socket RAPL: perf `power` PMU `energy-*` (scaled by `.scale`) on the PMU cpumask CPU of that socket, else powercap `energy_uj` for that domain (chosen at begin). |
| `intel_rapl.c`, `amd64_rapl.c` | `intel_x86_rapl` (`pkg/pp0/pp1/dram_energy`) and `amd_x86_rapl` (`core/pkg_energy`) on `x86_rapl`. |

## Laws

1. No LIKWID, no MSR, no fallback collectors. Never `msr_io`, `/dev/cpu/*/msr`, `power_read`,
   Intel `0x611…` / AMD `0xC001029A/B`, `intel_x86_pmc_gpr4` / `gpr8`, `intel_4pmc3` /
   `intel_8pmc3`, AMD `amd64_pmc`, native-MSR `amd64_df`, or emitted `amd_x86_pmc` / bare
   `amd_x86_uncore_df`. A missing PMU or failed open fails soft (law 7), never closed.
2. Scaled reads only, never `pinned` / `exclusive`. Every fd uses
   `PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING` and goes through
   `perf_read_scaled` (arm law 1). The kernel multiplexes against any other holder (`perf`,
   VTune, a user's LIKWID job, `nvidia-powerd`); exact while an event keeps a counter, a scaled
   estimate otherwise. No per-tick re-arm, no rotation, no reprogramming in collect.
3. Opens at begin / SIGHUP only. Collect is one bounded `read` per open fd
   (`.claude/rules/monitor/monitor-jitter-and-fidelity-priority.md`). PMU `type` and `cpumask` are read every begin,
   never hard-coded; no assumption on IMC / HBM instance count (`X86_UNCORE_MAX_DEVS`).
4. Verified event rows only. A raw code enters a class row only after it was checked with
   `perf` against the kernel's named event (FLOP codes also against an exact GEMM FLOP total,
   `scripts/perf_raw_flops_check.sh`) on that class. Never guess codes; SRF and Rome have no core
   row and fall under "unknown class" (generic events only, one log line, other keys
   `NOT_PRESENT`). A core event enters a row only when a metric, plot or roofline reads its
   key, and each row event is marked `reduced`, `full` or both (`modes[]`, `IN_REDUCED` / `IN_FULL`; `cpu_counter_mode`,
   `src/cpu_counter_mode.h`). The `reduced` set must fit the row's general counters minus the NMI
   watchdog without rotation. Current rows:
   - Intel SKX / CLX / ICX / SPR / EMR / GNR: `0xc7` `FP_ARITH_INST_RETIRED` only. `full`: the
     eight per-width umasks `0x01`-`0x80`. `reduced`: `0x04`, `0x80` and the combined umasks
     `0x03` (1 FLOP), `0x18` (4), `0x60` (8); with `cycles` on a general slot that is 6 of 8.
     Written exceptions: EMR / GNR use the `reduced` row without hardware evidence on those classes
     (begin logs `, unverified on this class`); CLX shares the SKX evidence (same core).
   - AMD Milan / Genoa (Zen3 / Zen4): `0xc0` and `0x03/0xff` -> `fp_ops_retired` (D10), same in
     both modes. Turin (Zen5): `0xc0`, `0x03/0x0f` -> `fp_ops_retired`; `full` adds `0x03/0xaf`
     + `0x03/0x8f` -> `amd_fp_dp_ops` (D12). Event `0x03` is a merged counter pair
     (`pair_event`, counts two general slots).
   - Uncore: Intel CAS per generation (SKX `0x04/0x03,0x0c`; ICX `0x04/0x0f,0x30`; SPR / EMR / GNR /
     SRF `0x05/0xcf,0xf0`, GNR / SRF scheduler 0 only); SPR HBM CAS (32-byte accesses, D21).
   - AMD DF Zen2 / Zen3 `dram_channel_data_controller_N` (Milan channels 0-7, checked on
     c317-016, campaign finding 26; Rome channels 0-1 only). Genoa / Turin: DRAM CAS on every
     `amd_umc_<N>` PMU, event `0x0a` with `rdwrmask` 1 (read) / 2 (write) (perf
     `umc_cas_cmd.rd` / `.wr`, 64 B each; UMC vs DF totals 1.011 / 1.007 on Turin c571-002,
     1.013 on Genoa c318-005). The PMU has no `umask` term and no sysfs `events/`, so a raw
     event places `umask` only when nonzero and `rdwrmask` only when nonzero; a set term the
     PMU's `format/` lacks fails to resolve. The Zen4 / Zen5 DF read / write beats per channel
     (Turin c573-002 0.986, Genoa c318-005 0.982) stay as the fallback set.
   - Rows: Rome / Milan one `chan<N>` row per DRAM channel of `amd_df` (rows-split class,
     `n_rows` 8). Genoa / Turin one `chan<N>` row per `amd_umc_<N>` PMU (indexed class), N the
     kernel's UMC index (Turin 24, el8 Genoa 12): a controller index, not a channel number;
     no socket fold, no fixed count. Never one key per channel. A row with no verified event
     emits `NOT_BUILT`.
4b. AMD uncore fit gate (`amd_uncore_fit`, `amd_x86_uncore_df.c`, all four families; Intel
   IMC / HBM have none). Each profile carries `n_counters`, the kernel's per-PMU counter count
   (DF Zen2 / Zen3 4, DF Zen4 / Zen5 16, UMC 4; 0 = unknown). At begin only (start, SIGHUP
   re-begin), events per CPU on one PMU <= `n_counters` opens in every mode. A set that does
   not fit opens when `cpu_counter_mode` is `full`, or `auto` and
   `amd_df/perf_event_mux_interval_ms` is above the kernel default
   (`cpu_counter_mode_auto_resolve` through `perf_read_mux`; an unreadable interval or tick
   counts as the default with one WARN). That decision is independent of the core PMU's
   interval and of the `$cpu_counter_mode` banner. Otherwise no fd opens and every key of every
   row, `pmu_*_time` included, emits `DISABLED`; validators FAIL a partly `DISABLED` AMD
   uncore type (`check_amd_uncore_disabled`). The daemon never writes sysfs; sites raise the
   interval themselves (`docs/explanation/x86-counters-and-roofline.md`
   #raise-the-amd_df-rotation-interval). Genoa / Turin with no `amd_umc_*` PMU fall back to
   the 24-event DF set under the same gate, never to a disabled type. The begin INFO line
   ends `; <pmu> <E> events per CPU, <C> counters[, mode <m>][, amd_df interval <I> ms,
   default <D> ms]: [fallback (no amd_umc PMU), ]fits|opened|disabled`; it avoids the token
   `cpu_counter_mode`, which is reserved for the core line that campaign scripts grep.
5. Keys, widths and vendor gating. Existing key names stay (no renames; the one exception,
   AMD DF `dram_chanN_bytes` -> per-row beat keys, went through the consumer migration). Shared counter keys
   are `W=48` and carry the software lifetime modulo 2^48 (O11); `fp_ops_retired`,
   `amd_fp_dp_ops` and the `pmu_*` times are `W=64`. Generic `instructions` -> `instr_retired_any` +
   `instr_retired`, `cycles` -> `cycles_unhalted_core` + `aperf`, `ref-cycles` ->
   `cycles_unhalted_ref` + `mperf`. On AMD (`is_amd`) the Intel fixed names
   (`instr_retired_any`, `cycles_unhalted_core`, `cycles_unhalted_ref`) and `mperf` are left
   unset (`NOT_PRESENT`; Genoa has no `ref-cycles`), while `instr_retired` / `aperf` are filled.
   `fp_ops_retired` (`U=FLOP`) is published on Intel and AMD in both modes: the sum of
   `g_flop_weight[e]` x lifetime over the selected FLOP events (Intel weight = FLOPs per
   instruction of the umask's width, AMD `0x03` weight 1), or the first selected event's code
   when any did not measure, never a partial sum. The eight Intel `fp_arith_inst_retired_*` keys
   are `full` only (`full_only` in the key map): in `reduced` they emit `DISABLED`, including the two
   whose events `reduced` opens for the total.
   Uncore counted keys are CAS / data-beat counts modulo 2^48; RAPL keys are `W=32` running totals
   in mJ since begin, published modulo 2^32 (never a per-read window).
6. Bridge-safe accumulators. Same shape as `arm_core_perf`: `life += (delta + 0.5)` only when
   the scaled delta is > 0; a failed read keeps `prev` so the next delta spans the gap; a re-seed
   adds 0. Never publish a raw kernel count. `test_x86_core_perf_bridge` locks this; the
   `x86perf` capability token tells consumers the x86 `host_cpu_hw` chain is bridgeable.
7. Fail soft: the key emits its sentinel (`.claude/rules/monitor/monitor-value-sentinel-contract.md`). Open errno
   maps through `perf_open_sentinel` (`EACCES`/`EPERM` -> `PERMISSION_DENIED`,
   `ENOENT`/`EINVAL`/`EOPNOTSUPP` or no row -> `NOT_PRESENT`, `EBUSY` -> `PMU_BUSY`); a failed read
   is `READ_FAILED`, `Δrunning == 0` with `Δenabled > 0` is `NOT_SCHEDULED`, a re-seed is
   `COUNTER_RESET`. An uncore key summed over several fds emits its sentinel rather than a
   partial sum. A key whose event is in the class row but outside the resolved mode emits
   `DISABLED` (code 12), never `NOT_PRESENT`; an event of the mode that fails to open keeps its
   own errno sentinel. A key no event of the row feeds is `NOT_PRESENT`, or `NOT_BUILT` when the
   profile lists it in `not_built` (SKX `dram_act_count` / `dram_pre_count_miss`) or another row
   of the class feeds it (DF rows of Rome channels 2-7). One log
   line per event (not per CPU). Every failure site goes through
   `stats_set_missing`, so the fault-injection matrix reaches it.
8. D6 sharing keys on x86. `host_cpu_hw` publishes `pmu_enabled_time`, `pmu_running_time`
   and (with a class row) `pmu_solo_running_time`; every IMC / HBM / DF row publishes
   `pmu_enabled_time` / `pmu_running_time` (`E,W=64,U=ns`, summed over the row's fds; no solo for
   uncore). Begin reads `/proc/sys/kernel/nmi_watchdog` (unreadable = on, logged `unknown`);
   the verdict and the solo baseline use the same numbers. Counters = the row's `gp_counters`
   (Intel 8, AMD 6), lowered to cfg `gp_counters` (CPUID `n_pmcs`; 0 = the row's) when smaller.
   With the watchdog on, Intel `cycles` costs one general slot (the watchdog holds its fixed
   counter) and AMD has one counter fewer free. Solo: fixed-counter events run all the time;
   general slots get min(1, free counters ÷ open general slots). Begin logs one line,
   `x86_core_perf: cpu_counter_mode=<eff> (requested <req>, interval <N> ms, default <D> ms),
   <S> general slots needed, <C> counters, nmi_watchdog=<0|1|unknown>: fits|will rotate`
   (the joint campaign parses it), and one WARN when `reduced` rotates because the CPU has
   fewer counters than its row (HT on, VM). Do not "fix" rotation by pinning.
8b. Runtime contention verdict (`perf_util_contention`). Each collect, `x86_core_perf_collect_cpu`
   feeds per-CPU general-slot and FLOP-event enabled / running deltas from `perf_read_scaled` (no
   new syscall). The ratio is relative to the solo share. Warn machine in every mode; gate machine
   only in effective `reduced`: both ratios below `pmu_contention_threshold` for
   `pmu_contention_window` collects, cleared after `pmu_contention_hold` s (>= `sample_freq_slow`),
   never set without the warn state. The first measured collect after begin seeds both. While
   gated, the FLOP events that read OK carry `PMU_CONTENDED`; the override runs after the event
   loop so alias slots are covered. The fds stay open with no re-begin, and the lifetimes keep
   growing. The holder scan (`perf_util_holders`, 4096 pids / 4096 fds / 20 ms) runs only when the
   WARN is logged. The FLOP set is `x86_core_event_flop_weight`, shared by reader and publisher.
9. Uncore socket coverage. A row sums every CPU of its PMU's `cpumask` (one per socket or
   die), so Intel IMC rows count all sockets (about 2x the per-socket LIKWID history on
   2-socket nodes). When a cpumask names fewer CPUs than the node has sockets (el8 `amd_df`
   and every `amd_umc_<N>` sit on CPU 0 and count socket 0 only, D13; coverage is the union of
   a PMU kind's cpumask CPUs, so Turin's `amd_umc_<N>` on CPU 0 or 64 cover both sockets)
   begin logs it once; do not add an MSR workaround.
10. RAPL. Probe the perf `power` PMU `events/energy-{pkg,cores,gpu,ram}` (with `.scale`,
    Joules) per socket, then powercap zones (`package-N` / `core` / `uncore` / `dram`); program
    only present domains. A domain neither source can read emits its sentinel every collect; a
    type with no readable domain on any socket is disabled with one error line. Do not gate RAPL
    on `MONITOR_ARCH_*`. Flat RAPL rows under load are a failure, not idle.
11. Family-named types, server CPUID ranges. DF `st_name`s are
    `amd_x86_uncore_df_{rome,milan,genoa,turin}`, IMC `intel_x86_uncore_imc_{skx,icx,spr,emr,gnr,srf}`
    (ICX rows keep `mdev<N>` names). EPYC allowlists are server model ranges only
    (`amd_cpuid_match.c`).
12. Tests use the fake perf layer (`tests/test_fake_perf.{c,h}`: TMPDIR sysfs + pipe fds) and
    run on every host: `test_x86_core_perf`, `test_x86_core_perf_bridge`,
    `test_cpu_counter_x86_publish`, `test_x86_uncore_perf`, `test_x86_uncore_fit`, `test_x86_rapl`,
    `test_rapl_powercap`,
    the IMC / DF schema tests and the `test_fault_inject_*` matrix. New event rows need a test row
    and the hardware evidence cited in the plan.

## Live healthy bar (x86 canary)

Unit `active`, shm age &lt; 300 s; `@full` has `host_cpu_hw`, the node's IMC or DF type and a
non-flat RAPL type. Judge `host_cpu_hw` under load on `instr_retired` / `aperf` (both vendors),
`retired_instructions` (AMD) or `cycles_unhalted_core` (Intel); idle CPUs may stay flat. The
journal's `x86_core_perf: cpu_counter_mode=` line says `fits` on a node in `reduced` (else the
low-counter WARN follows it). `pmu_running_time` ÷ `pmu_enabled_time` well below the solo share means another PMU user.

## Overlap

- `.claude/rules/monitor/monitor-arm-direct-perf.md` - Grace readers and the shared `perf_util` helper.
- `.claude/rules/monitor/monitor-value-sentinel-contract.md` - sentinel codes, bridgeable vs chain-breaking, fault matrix.
- `.claude/rules/monitor/monitor-emitted-variable-naming.md`, `.claude/rules/monitor/monitor-schema-keys-headers.md` - key names and `E,W=` tokens.
- `.claude/rules/monitor/monitor-consumer-schema-migration.md` - 3.1 x86 meaning changes (`monitor/docs/reference/legacy-formats.md`).
- `.claude/rules/monitor/monitor-shm-message-correctness.md` - x86 key checks in `scripts/lib/papi_shm_validate.py`, `x86perf` slug token.

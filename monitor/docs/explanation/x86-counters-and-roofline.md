# x86 counters and roofline peaks

This page explains how the monitor reads x86 core, uncore and RAPL counters, and how `host_roofline_peak` publishes hardware peaks.
It is for monitor developers and for analysis developers who interpret those keys.

On x86 the monitor reads CPU performance counters, memory-controller uncore counters and RAPL energy with its own direct `perf_event` readers.
No PMU library is built or linked on any architecture, and the monitor never reads or writes MSRs, not even as a fallback.
`x86_core_perf` opens the core events per CPU for `host_cpu_hw` (published by `cpu_counter_metrics`), `x86_uncore_perf` reads the sysfs `uncore_imc_<N>`, `uncore_hbm_<N>`, `amd_umc_<N>` and `amd_df` PMUs, and `x86_rapl` reads the perf `power` PMU with a per-domain powercap (`energy_uj`) fallback.
The Grace readers use the same model; [the design page](design.md#scaled-counters-and-pmu-sharing) explains scaling and sharing.

## Backend selection

Configure selects the CPU counter backend with `--with-cpu-counter-backend={auto|x86|arm}`.
`--with-cpu-counter-backend=x86` is the `auto` choice (the default) on x86 hosts; `auto` is `arm` elsewhere, and `x86` is rejected on non-x86 hosts.
The CPU vendor (Intel or AMD) is read at runtime; no compile-time vendor switch exists.
The x86 backend defines `MONITOR_CPU_BACKEND_X86` (Automake conditional `CPU_BACKEND_X86`).
Every type begins in plain registry order, `host_cpu_hw` included, because each direct perf reader opens its own fds (`test_stats_runtime_begin_order`).
The capability slug carries `x86perf` for the x86 backend, for example `x86_64-ver3.1-hw-ib-nvgpu-intelgpu-lustre-beegfs-x86perf-sent4-slowtier1`.

## Read model

- Every event of the class row opens at startup or SIGHUP, in every `cpu_counter_mode`, and is read each collect with `time_enabled` / `time_running` scaling.
- The always-on events get one fd each and count all the time.
  When the rest of the set does not fit the counters left beside them, the monitor rotates it itself (`perf_util_rotate`): the other events sit in perf groups that each fit those counters, read with `PERF_FORMAT_GROUP`, and exactly one group counts per collect ([self-rotation](#self-rotation)).
- Fail soft: a missing PMU or a failed open leaves `host_cpu_hw` and the uncore and RAPL types enabled.
  Each key without a counter emits its value sentinel (`NOT_PRESENT`, `PERMISSION_DENIED`, `PMU_BUSY`, `READ_FAILED`, `NOT_SCHEDULED`, `COUNTER_RESET`), and one journal line names the event.
- A key whose group is not counting this collect emits `ROTATED_OUT` (`-14`), configuration and never a failure; no key is left out for lack of counters, so no key emits `DISABLED` (`-12`).
- In `reduced`, a CPU whose counters another program takes emits `PMU_CONTENDED` (`-13`) on the FLOP-total keys while the contention lasts ([counter contention](#counter-contention)).
- Shared counter keys are `W=48` (lifetime modulo 2^48); `fp_ops_retired`, `amd_fp_dp_ops` and the `pmu_*` times are `W=64`.

### Self-rotation

The core readers (`x86_core_perf`, Grace `arm_core_perf`) and the AMD uncore reader share one rotation helper, `perf_util_rotate`:

- Begin partitions the events that are not always on into groups that fit the free counters (first-fit decreasing by counter slots; a composite's members, such as the AMD DP pair or a DF channel's read and write, share a group when they fit together), opens each group disabled under one leader per CPU, and reads it once to seed it.
- Each collect reads the always-on fds and the active group (one read per CPU), and the rotated-out groups publish `ROTATED_OUT` without a read.
  After every CPU is read, one step per CPU disables the active group and enables the next (`PERF_EVENT_IOC_DISABLE` / `PERF_EVENT_IOC_ENABLE` with `PERF_IOC_FLAG_GROUP`), on one group index for the whole node; no timer is added.
- The active group's delta is scaled by enabled / running and then by the wall time since that group's previous active read over its enabled time this collect, so its next value spans the collects it missed; a consumer bridges the `-14` gap (at most G-1 collects in a row).
- A key in a rotated group carries the schema option `G=<n>`, and the header line `$cpu_counter_mode <effective> <requested> rotated <G>` gives the core G ([raw data format](../RAW_DATA_FORMAT.md)).
- A composite key whose members sit in different groups (`fp_ops_retired` in `full`, Zen5 `amd_fp_dp_ops`) publishes the sum of its members' last measured lifetimes once each has measured, so it stays monotone.
- A failed `ENABLE` makes that group's next read on that CPU `READ_FAILED`; a failed `DISABLE` skips the `ENABLE` on that CPU (never two groups enabled), the group that should have run reads `READ_FAILED`, and both ioctls are retried at the next step.
  The first failure on a CPU logs one warning; the DEBUG fault points `perf_ioctl_enable` and `perf_ioctl_disable` force them.
- The core groups reopen only for an outside holder in `reduced` ([counter contention](#counter-contention)).

## Core events

`x86_core_perf.c` opens the core events per CPU on the sysfs `cpu` PMU.
It takes `instructions`, `cpu-cycles` and `ref-cycles` from sysfs (else the generic `PERF_TYPE_HARDWARE` ids) and every other event from a per-class raw row verified on that class.
Each row event is marked `reduced`, `full` or both: the conf key `cpu_counter_mode` picks the marked events `fp_ops_retired` sums and the always-on set; every row event opens in both modes.

| Class                               | Keys filled                        |
| ----------------------------------- | ---------------------------------- |
| Intel SKX, CLX, ICX, SPR, EMR, GNR  | Intel core set (below)             |
| AMD Milan, Genoa (Zen3, Zen4)       | AMD core set (below)               |
| AMD Turin (Zen5)                    | AMD core set, plus `amd_fp_dp_ops` |
| Other x86 (SRF, Rome, client parts) | Generic events only, in every mode |

The Intel core set is:

- `instr_retired_any` and `instr_retired` (instructions), on a fixed counter.
- `cycles_unhalted_core` and `aperf` (cycles); `cycles_unhalted_ref` and `mperf` (ref-cycles), on fixed counters.
- `fp_ops_retired` (`E,W=64,U=FLOP`), total FLOPs, in both modes.
- The eight `fp_arith_inst_retired_*` widths, in both modes.

The AMD core set is `retired_instructions` and `fp_ops_retired` (total FLOPs, event `0x03`), plus `instr_retired` and `aperf` from the generic events.
On Turin, `amd_fp_dp_ops` counts packed and scalar double-precision FLOPs, so single precision is total minus double.

On other x86 classes only the generic events report (Intel: the instructions, cycles and ref-cycles key pairs; AMD: `instr_retired` and `aperf`), one journal line says so, every other key is `NOT_PRESENT`, and `pmu_solo_running_time` is not published.

On AMD the Intel fixed-counter names (`instr_retired_any`, `cycles_unhalted_core`, `cycles_unhalted_ref`) and `mperf` emit `NOT_PRESENT`; Genoa has no `ref-cycles`.
Util, clock, `arm_*` and `dram_chan*` keys emit `NOT_PRESENT` on x86 rows: Grace fills the util, clock and `arm_*` keys, and AMD DRAM traffic is on the `amd_x86_uncore_df_*` `chan<N>` rows.

Idle CPUs may show flat rows, so judge counter health under load, for example `taskset -c <CPU> bash -c 'while true; do :; done'`.
With `@full` tier tokens a census awk reads the CPU as `$2` and the Intel fixed counters as `$10 $11 $12`.

### Counter modes

`cpu_counter_mode` (`src/hpcperfstats.conf`, read at start and on SIGHUP) takes `auto`, `reduced` or `full`; any other value logs one warning and means `auto`, and so does a missing line.
The value older releases used for `reduced` still runs `reduced`, with one warning ([legacy formats](../reference/legacy-formats.md#cpu-counter-mode-banner)).

- `reduced` keeps cycles and instructions always on where they fit, plus the mode's FLOP-total events when they fit beside them, so `fp_ops_retired` is counted every collect; every other row event rotates on the counters left.
  When even that set does not fit (Hyper-Threading on, a VM), the FLOP-total events rotate too.
- `full` opens the whole row as one set when it fits the free counters, or when the `cpu` PMU's mux interval is raised above the kernel default (the kernel then rotates it at that interval and the counts are scaled estimates).
  At the default interval a set that does not fit keeps cycles and instructions always on where they fit and rotates the FLOP-width events; `fp_ops_retired` sums the per-width events.
- On Turin, where the DP pairs cannot fit beside cycles, instructions and the FLOP total, only the FLOP total stays always on in either mode, and cycles and instructions rotate.
- `auto` resolves at begin: `full` when `/sys/bus/event_source/devices/cpu/perf_event_mux_interval_ms` is above the kernel default (one timer tick from `clock_getres(CLOCK_MONOTONIC_COARSE)`, at least 1 ms), else `reduced`.
  An unreadable or invalid interval or tick gives `reduced` and one warning; an explicit `full` reads the interval the same way.

The pros and cons for a site are in [build the RPM](../how-to/build-the-rpm.md#choose-the-cpu-counter-mode).
The header line `$cpu_counter_mode <effective> <requested> rotated <G>` records both values and the core group count ([raw data format](../RAW_DATA_FORMAT.md)); the effective mode is `n/a` when the core reader did not start (no core PMU, no core counter opened, or `host_cpu_hw` disabled).

| Class            | Events in both modes                                             | Summed in `reduced` only    | Summed in `full` only                               | General slots (watchdog on) | Counters |
| ---------------- | ---------------------------------------------------------------- | --------------------------- | --------------------------------------------------- | --------------------------- | -------- |
| Intel SKX .. GNR | fixed instructions, cycles, ref-cycles; `0xc7/0x04`, `0xc7/0x80` | `0xc7/0x03`, `0x18`, `0x60` | `0xc7/0x01`, `0x02`, `0x08`, `0x10`, `0x20`, `0x40` | 12                          | 8        |
| AMD Milan, Genoa | instructions (`0xc0`), cycles, `0x03/0xff` pair                  | none                        | none                                                | 4                           | 6        |
| AMD Turin        | instructions (`0xc0`), cycles, `0x03/0x0f` pair                  | none                        | `0x03/0xaf` and `0x03/0x8f` pairs (`amd_fp_dp_ops`) | 8                           | 6        |

The group count G with no outside holder:

| Node                                                | Mode      | Always on                                                    | Rotated                                        | G   |
| --------------------------------------------------- | --------- | ------------------------------------------------------------ | ---------------------------------------------- | --- |
| Intel, Hyper-Threading off, watchdog on             | `reduced` | instructions, cycles, ref-cycles, the five FLOP-total umasks | `0x01`, `0x02`, `0x08`, `0x10`, `0x20`, `0x40` | 3   |
| Intel, Hyper-Threading off, watchdog off            | `reduced` | the same                                                     | the same six                                   | 2   |
| Intel, Hyper-Threading off, watchdog on             | `full`    | instructions, cycles, ref-cycles                             | the eight per-width umasks                     | 2   |
| Intel, Hyper-Threading off, watchdog off            | `full`    | the whole set (fits)                                         | none                                           | 1   |
| Intel, Hyper-Threading on (4 counters), watchdog on | `reduced` | instructions, cycles, ref-cycles                             | the five FLOP-total umasks and the six others  | 4   |
| AMD Milan, Genoa                                    | either    | the whole set (fits)                                         | none                                           | 1   |
| AMD Turin, watchdog on                              | either    | the FLOP total pair                                          | instructions, cycles and the two DP pairs      | 2   |
| AMD Turin, watchdog off                             | either    | the FLOP total pair                                          | the two DP pairs; instructions and cycles      | 2   |

- Every key publishes in both modes; a rotated key emits `ROTATED_OUT` on the collects its group does not count, and an event that fails to open keeps its own sentinel (`PMU_BUSY`, `PERMISSION_DENIED`, ...).
- Zen3 / Zen4 have no FP64 / FP32 split, so `full` equals `reduced` there; uncore and RAPL types do not depend on the mode.
- The `reduced` combined umasks have no hardware check on EMR and GNR, so begin adds `unverified on this class` there.

### Grace counter modes

Grace (`arm_core_perf`, Neoverse V2 with 6 general counters plus the cycle counter) takes the same conf key and the same `auto` rule, read from its own `armv8_pmuv3_*/perf_event_mux_interval_ms`.
Both modes open all nine core events; `cpu_cycles` is on the cycle counter, the other eight are general events.

| Mode      | Always on                                                              | Rotated                                                                             | G   |
| --------- | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------------- | --- |
| `reduced` | `cpu_cycles`, `inst_retired`, `fp_fixed_ops_spec`, `fp_scale_ops_spec` | `fp_dp_spec`, `fp_sp_spec`, `fp_hp_spec`, `ase_sve_int8_spec`, `ase_sve_int16_spec` | 2   |
| `full`    | `cpu_cycles`, `inst_retired`                                           | the other seven, with `fp_fixed_ops_spec` and `fp_scale_ops_spec` in one group      | 2   |

`arm_est_flops` (FIXED + SCALE) is published in both modes.
`full` at a raised interval opens all nine as one set for the kernel to rotate (G 1).
The aarch64 RPM installs the conf with `cpu_counter_mode full`; on aarch64 a conf without the line, or with `auto`, runs `reduced` at the stock interval.
Begin logs one line in the x86 shape, for example (wrapped here):

```text
arm_core_perf: cpu_counter_mode=full (requested full, interval 1 ms,
default 1 ms), 8 general events (1 always on, 7 rotated), 6 counters:
rotated 2
```

### Total FLOPs (`fp_ops_retired`)

`fp_ops_retired` is the FLOP-weighted sum over the FLOP-total events of the resolved mode, on Intel and AMD.
Intel `FP_ARITH_INST_RETIRED` counts instructions (an FMA counts twice), so each count is weighted by the FLOPs per instruction of its width:

| Intel umask    | Width                                       | Weight |
| -------------- | ------------------------------------------- | ------ |
| `0x01`, `0x02` | scalar double, scalar single                | 1      |
| `0x04`         | 128-bit double                              | 2      |
| `0x08`, `0x10` | 128-bit single, 256-bit double              | 4      |
| `0x20`, `0x40` | 256-bit single, 512-bit double              | 8      |
| `0x80`         | 512-bit single                              | 16     |
| `0x03`         | scalar single + double (`reduced`)          | 1      |
| `0x18`         | 128-bit single + 256-bit double (`reduced`) | 4      |
| `0x60`         | 256-bit single + 512-bit double (`reduced`) | 8      |

AMD event `0x03` already counts FLOPs (weight 1).
When any of the summed events did not measure this interval, `fp_ops_retired` carries that event's sentinel, never a partial sum: any failure wins over `PMU_CONTENDED`, which wins over `ROTATED_OUT`.
Members in different rotation groups publish the sum of their last measured lifetimes instead of `ROTATED_OUT` ([self-rotation](#self-rotation)).

### Begin verdict

Begin logs one journal line that says whether the opened events fit the counters, for example (wrapped here):

```text
x86_core_perf: cpu_counter_mode=reduced (requested auto, interval 1 ms,
default 1 ms), 12 general slots needed, 8 counters, nmi_watchdog=1:
rotated 3
```

- `interval` and `default` are the `cpu` PMU mux interval and the kernel default in ms (`unknown` when unreadable).
- General slots: 0 for an Intel fixed-counter event, 2 for the AMD paired event `0x03`, else 1, summed over every row event.
  The NMI watchdog holds Intel's fixed cycles counter, so with the watchdog on Intel `cycles` takes a general slot.
- Counters: the row's general counters (Intel 8, AMD 6), lowered to the CPU's CPUID count when that is smaller (Intel SKX / CLX with Hyper-Threading on, some VMs).
  On AMD the watchdog takes one general counter, so the free counters are one fewer.
- `nmi_watchdog` is read from `/proc/sys/kernel/nmi_watchdog`; when it cannot be read it is `unknown` and counted as on.
- The line ends `fits` when the whole set fits the free counters, `rotated <G>` when the monitor rotates it, or `opened` when `full` at a raised interval opens a set that does not fit; a `reduced` row on EMR or GNR adds `, unverified on this class`.
- A rotated set adds one line naming the always-on events and each group, for example `x86_core_perf: always on: instructions cycles ...; group 0: fp_scalar_double fp_scalar_single; group 1: ...`.
- When the mode's always-on set does not fit because the CPU has fewer counters than its row, one warning follows: `x86_core_perf: <N> general counters per CPU (row expects <R>: hyperthreading on or a VM): the cpu_counter_mode <mode> always-on set does not fit; its events rotate in <G> groups`.

### PMU sharing on x86

`host_cpu_hw` rows carry `pmu_enabled_time`, `pmu_running_time` and, on a class with an event row, `pmu_solo_running_time`.
The times sum the always-on fds and the active group; a rotated-out group adds nothing.
The solo baseline uses the same slots and free counters as the begin verdict, per group: events on a fixed counter count as always running, and each general slot gets `min(1, free counters / general slots of the always-on events plus the active group)`.
With self-rotation that is 1, so running time equals solo time on a quiet node; a set the kernel rotates (`full` at a raised interval) gets the lower share.
With the watchdog on, Intel `cycles` therefore gets the general share, and the watchdog's AMD counter is not counted as free, so neither shows up as outside sharing.

### Counter contention

Another program that opens core events (`perf stat -a`, a profiler, `nvidia-powerd` on GB200) shares the counters with the monitor, and the kernel then multiplexes both.
The monitor notices this from data it already reads: every collect, each core reader (`x86_core_perf`, `arm_core_perf`) passes each CPU's enabled and running time of its always-on fds and active group to `perf_util_contention`, with no extra system call.
The ratio is running time divided by enabled time times the solo share, so the monitor's own self-rotation reads about 1 and never warns or gates; only time lost to other programs lowers it.

- Warn state (every mode): a CPU turns contended after `pmu_contention_window` consecutive collects whose general-event ratio is below `pmu_contention_threshold`, and clear again after `pmu_contention_hold` seconds at or above it.
- Gate state (effective `reduced` only): the same rule, but a collect counts only when the ratio of the FLOP-total events (the events `fp_ops_retired` sums on x86, `fp_fixed_ops_spec` / `fp_scale_ops_spec` on Grace) is below the threshold too; a gate clears with the warn state at the latest.
  While gated, that CPU's FLOP-total keys print `-13` (`PMU_CONTENDED`) instead of a multiplexed estimate (`fp_ops_retired` and, on Intel, the per-width keys of its members; Grace `arm_est_flops`), also on a collect where their group is rotated out; the other keys keep their values.
  `full` never gates: its counts are estimates anyway.
- The first measured collect after a start or SIGHUP sets both states directly, so a node that starts contended logs its WARN, and in `reduced` gates, on that collect.

#### Holder budget (`reduced`)

In effective `reduced`, a CPU turning contended may leave fewer counters to the monitor than its plan uses.
On that enter the core reader computes the counters left beside the holder as `m + free - m / s`, rounded down: `m` is the monitor's own open general slots, `free` its free counters and `s` the running share over every general-slot fd read that collect.

- When that budget changes the partition, the core groups close and reopen for it (always-on events included when the budget falls below the always-on set), seeded and restarted at group 0, at most once per `pmu_contention_hold`.
  The warn and gate state carry over, a stats header is forced so the banner's `rotated <G>` and the schema's `G=<n>` show the new plan, and the collect right after the reopen publishes `READ_FAILED` for that reader's event keys; the next read spans the gap.
- While the holder scan still finds a holder the budget stays; it is restored only when the scan finds no other `perf_event` holder, with the same reopen.
- When the holder alone overflows the counters (budget below 1, `nvidia-powerd` on GB200) nothing is re-planned: the kernel's rotation is the holder's.
- Effective `full` (`full` in the conf, or `auto` resolved to full) never shrinks, re-plans or reopens for a holder: its plan, and its self-rotation at the default interval, stay as they are, and the ENTER WARN says the monitor loses counter time.
  On GB200 the packaged Grace `full` beside `nvidia-powerd` therefore logs this WARN once an hour.

The node logs one WARN when the first CPU turns contended and one INFO when the last one clears, for example:

```text
x86_core_perf: PMU counters shared on 48 of 48 CPUs (running 24% of solo
over 10 collects); possible holders: perf (412 perf fds);
cpu_counter_mode reduced: FLOP keys publish PMU_CONTENDED on contended
CPUs; 5 of 7 counters left beside the holder: core groups re-planned
x86_core_perf: PMU counters free again (all CPUs at or above 90% of
solo for 600 s); FLOP keys publish again
x86_core_perf: no other perf_event holder found: 7 counters restored,
core groups re-planned
```

- `possible holders` comes from a bounded `/proc` scan for `anon_inode:[perf_event]` fds, run only when the WARN is logged and, while the budget is shrunk, once per hold to decide the restore: at most 4096 processes, 4096 fds per process and 20 ms.
  A perf fd is not a counter, so the names are candidates, not proof.
  When a cap stops the scan the text ends `scan truncated` and the budget stays; a holder with thousands of fds (`nvidia-powerd` on GB200 holds about 3168) can be missed then.
- The budget clause of the WARN in `reduced` is one of: `<b> of <n> counters left beside the holder: core groups re-planned`, `: groups unchanged`, `: groups kept` (the budget still fits the plan), `: re-plan held back (one per <hold> s)` or `: no perf group plan fits them, groups kept`; or `the holder alone overflows the <n> counters: the kernel's rotation is the holder's, groups not re-planned`.
- In `full` the WARN ends `cpu_counter_mode full: counters left as they are` (with `auto`: why `auto` chose `full`) and then `; cpu_counter_mode full keeps its counter plan beside the holder: the monitor shares counters with it and loses counter time`, and the INFO has no FLOP clause.
- A re-plan on Grace also logs `arm_core_perf: core groups re-planned for <n> general counters: <G> group(s)`; on x86 it logs the always-on and group line of the begin verdict again.
- At most one WARN and one INFO per hour each, kept across SIGHUP; further enters inside the hour are counted as `pmu_contention_enter_delta` in the hourly status line, and the leave of such an episode logs nothing.
  The restore INFO is not rate-limited by that hour; it follows at most one reopen per hold.
- The startup `Config:` line prints the settings in force as `pmu_contention=<window>/<threshold>/<hold>s`.

The three conf keys (`src/hpcperfstats.conf`) each have one default; an invalid value logs one warning and uses the default, and a removed line means the default after SIGHUP:

| Key                        | Default | Meaning                                                                                   |
| -------------------------- | ------- | ----------------------------------------------------------------------------------------- |
| `pmu_contention_window`    | `10`    | Consecutive collects below the threshold before a CPU turns contended (1-1000)            |
| `pmu_contention_threshold` | `0.9`   | Fraction of the solo share below which a collect counts as contended (above 0, at most 1) |
| `pmu_contention_hold`      | `600`   | Seconds at or above the threshold before a CPU clears; never below `sample_freq_slow`     |

- The window counts collects, not seconds: job begin and end and the schema rotation flush add collects outside `sample_freq`, so 10 collects is 300 s at `sample_freq 30` only when none of those falls inside it.
- The hold is in seconds on the monotonic clock. An explicit value below `sample_freq_slow` logs one warning and uses `max(600, sample_freq_slow)`; without a line the hold is `max(600, sample_freq_slow)`. So a gated episode always spans at least one `@full` row, and the FLOP keys are fast-tier, so every row of the episode carries `-13`.
- A task-attached holder (`perf stat <cmd>`, a profiler inside a job) loses to the monitor's CPU-wide events in the kernel's scheduling order, so it usually starves itself and causes no WARN.
- A class without a verified row has no solo share, so it has no verdict.

## Uncore DRAM counters

`x86_uncore_perf.c` reads per-generation profiles, sysfs event names first, else verified raw terms placed through the PMU `format/` files; it assumes no box count and opens one fd per (event, cpumask CPU).

- `intel_x86_uncore_imc_{skx,icx,spr,emr,gnr,srf}` read CAS counts on every `uncore_imc_<N>` PMU (`mbox<N>` rows; ICX keeps `mdev<N>`).
- SPR and EMR also read `hbm_cas_*` on every `uncore_hbm_<N>` (`hbm<N>` rows, up to 32); each HBM CAS is 32 bytes.
- GNR and SRF read scheduler 0 (`CAS_COUNT_SCH0`).
- `amd_x86_uncore_df_{rome,milan}` read 64-byte DRAM data beats on `amd_df`, one `chan<N>` row per DRAM channel (8), read and write in one event (`dram_data_beats`).
- `amd_x86_uncore_df_{genoa,turin}` read DRAM CAS commands (64 bytes each) on every `amd_umc_<N>` memory-controller PMU: event `0x0a` with `rdwrmask` 1 for `dram_read_beats` and 2 for `dram_write_beats` (perf's `umc_cas_cmd.rd` / `.wr`).
  Each `amd_umc_<N>` PMU is one `chan<N>` row, with N the kernel's UMC index (24 rows on Turin, 12 on el8 Genoa); N names a memory controller, not a physical channel, and rows follow the PMUs the kernel lists.
- On a kernel without `amd_umc_<N>` PMUs, Genoa and Turin read the `amd_df` Zen4 / Zen5 set instead: read and write beats on 12 `chan<N>` channel rows, under the fit rule below; begin says `fallback`.

Each row sums every CPU of its PMU's `cpumask` (one per socket or die), so a row covers all sockets, and each row carries `pmu_enabled_time` and `pmu_running_time`.
SKX `dram_act_count` and `dram_pre_count_miss` and the DF rows of Rome channels 2-7 emit `NOT_BUILT`, because no hardware-verified encoding exists.
UMC CAS x 64 bytes matched the DF beats x 64 bytes of the same load within 1.3% (Turin c571-002, Genoa c318-005); the DF Zen4 / Zen5 channels 0-11 are verified on Turin and Genoa (ratio 0.982 on c318-005).
On el8 kernels `amd_df` and every `amd_umc_<N>` sit on cpumask CPU 0 of a 2-socket node and count socket 0 only (LS6 Milan and Genoa); begin logs that once per PMU kind.

### AMD uncore fit

An AMD uncore set that does not fit its PMU's counters is rotated by the monitor ([self-rotation](#self-rotation)), unless the configuration lets the kernel rotate it.
At begin (start and SIGHUP) the collector compares the events one CPU opens on one PMU with that PMU's counters:

| Part                           | Set                    | Events / counters | `reduced`   | `auto` or `full`, `amd_df` interval at the default | `auto` or `full`, `amd_df` interval raised |
| ------------------------------ | ---------------------- | ----------------- | ----------- | -------------------------------------------------- | ------------------------------------------ |
| Rome                           | `amd_df` channels 0-1  | 2 / 4             | fits        | fits                                               | fits                                       |
| Milan                          | `amd_df` channels 0-7  | 8 / 4             | `rotated 2` | `rotated 2`                                        | `opened`                                   |
| Genoa, Turin                   | `amd_umc_<N>` CAS      | 2 / 4 per PMU     | fits        | fits                                               | fits                                       |
| Genoa, Turin without `amd_umc` | `amd_df` channels 0-11 | 24 / 16           | `rotated 2` | `rotated 2`                                        | `opened`                                   |

- A set that fits opens whole in every mode.
- A set that does not fit is split into groups of the PMU's counter count per cpumask CPU, a DF channel's read and write in one group, and one group counts per collect; a rotated-out row emits `ROTATED_OUT` (`-14`) on every key, `pmu_enabled_time` and `pmu_running_time` included, and every key carries `G=<n>`.
  `reduced` always rotates such a set.
- `full`, and `auto` resolved to full, open the whole set when `amd_df/perf_event_mux_interval_ms` is above the kernel default (the same one-tick rule as the core interval); the kernel then rotates it at that interval and the counts are scaled estimates.
- The decision reads the `amd_df` interval apart from the core PMU's: core `full` with Milan DF self-rotated, or core `reduced` with Milan DF rotated too, are both valid; the `$cpu_counter_mode` banner describes the core only.
- An unreadable `amd_df` interval or timer tick counts as the default, with one warning.
- Intel IMC and HBM have no fit rule.

The collector's begin INFO line ends with the verdict, for example (wrapped here):

```text
amd_x86_uncore_df_milan: 8 row(s), 8 counter fd(s) open via direct
perf; amd_df 8 events per CPU, 4 counters, mode auto, amd_df
interval 1 ms, default 1 ms: rotated 2
```

The verdict word is `fits`, `opened` or `rotated <G>`, preceded by `fallback (no amd_umc PMU),` on the Genoa / Turin DF set; the interval and default appear only when `auto` or `full` read them.

## Raise the amd_df rotation interval

A Milan site (or a Genoa / Turin site on a kernel without `amd_umc` PMUs) that wants the whole DF set opened, rotated by the kernel instead of the monitor, under `cpu_counter_mode auto` or `full` raises the `amd_df` PMU's rotation interval above the kernel default (1 ms on RHEL), for example to 10 ms.
The daemon never writes it; as root:

```bash
D=/sys/bus/event_source/devices/amd_df
cat "$D/perf_event_mux_interval_ms"
echo 10 >"$D/perf_event_mux_interval_ms"
systemctl reload hpcperfstats
```

- The daemon reads the interval only at begin, so it takes effect at the next start or SIGHUP (`systemctl reload hpcperfstats`); the begin line then ends `opened`.
- The sysfs value resets at boot. To keep it, write it from a oneshot unit that runs before the daemon, for example `/etc/systemd/system/amd-df-mux.service`:

```ini
[Unit]
Description=Raise the amd_df perf rotation interval
Before=hpcperfstats.service
ConditionPathExists=/sys/bus/event_source/devices/amd_df

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'echo 10 >/sys/bus/event_source/devices/amd_df/perf_event_mux_interval_ms'

[Install]
WantedBy=multi-user.target
```

Enable it with `systemctl enable amd-df-mux.service`; a udev rule on the `event_source` subsystem that sets the same attribute works too.

- The interval belongs to the PMU, not to the monitor: every `amd_df` reader on the node (`perf stat`, a user's profiler) rotates at the new interval.
  A longer interval means fewer rotation interrupts, and each event's time slices get longer, so scaled counts over windows of a few intervals become coarser.
- The core PMU's interval (`devices/cpu`) is a separate file and a separate `auto` decision ([counter modes](#counter-modes)).

Analysis roofline and memory-bandwidth metrics probe `dram_cas_*` only, so HBM-primary SPR nodes also need the `hbm_cas_*` pairs on the analysis side.

## RAPL energy

`intel_x86_rapl` and `amd_x86_rapl` (`x86_rapl.c`) publish one row per socket; [source modules](../reference/source-modules.md) lists their keys and units.

## CPU classes

Intel types target SKX and later server parts:

| Class           | CPUID family_model     |
| --------------- | ---------------------- |
| Skylake-X       | `06_55`, stepping < 5  |
| Cascade Lake    | `06_55`, stepping >= 5 |
| Ice Lake server | `06_6a`, `06_6c`       |
| Sapphire Rapids | `06_8f`                |
| Emerald Rapids  | `06_cf`                |
| Granite Rapids  | `06_ad`                |
| Sierra Forest   | `06_af`                |

Intel CHA and CBOX collectors are not shipped, and Sandybridge through Broadwell are not classified.
EPYC types use server model ranges only (`amd_cpuid_match.c`).

## Roofline peaks

`host_roofline_peak` publishes per-host peak FLOP rates and memory and I/O bandwidths, including `cpu_peak_hbm_bw_bytes_per_s` from the EDAC HBM and DDR split, with `peak_calc_version` 2.
Each peak names its source.

| `gpu_peak_source` | Meaning                                           |
| ----------------- | ------------------------------------------------- |
| 0                 | Fail-open (unknown or zero)                       |
| 1                 | Probed (DRM sysfs)                                |
| 2                 | Vendor NVML (GPU FLOPS)                           |
| 3                 | Vendor `nvidia-smi` (FLOPS, PCIe IO)              |
| 4                 | GPU identity table (allowlisted HBM peak by name) |

| `cpu_peak_source` | Meaning                                                                             |
| ----------------- | ----------------------------------------------------------------------------------- |
| 0                 | Fail-open                                                                           |
| 1                 | Probed (EDAC, procfs)                                                               |
| 2                 | Identity table (Grace CPU part `0xd4f`, or x86 and AMD CPUID DRAM or HBM allowlist) |

### How peaks are derived

- GPU FLOPS are NVML-first (SM count and SM clock).
  The smi fallback uses the confirmed fields `name,clocks.max.sm,compute_cap` plus the SM identity table, never `cuda.cores` or `multiprocessor.count`, which are invalid on this driver stack.
- The FP64:FP32 ratio comes from compute capability (`roofline_nvidia_fp64_ratio_from_cc`): Kepler CC 3.5 and 3.7 non-GeForce parts and GeForce TITAN use 1/3, other Kepler 1/24.
- When DRM memory attributes are empty, memory bandwidth uses the allowlisted HBM and GDDR tables.
- On GH200, DRM may expose a misleading PCIe x1 link while NVLink-C2C is the real CPU-GPU link, so the published C2C value replaces the weaker PCIe-derived I/O peak.
- HBM3e is never inferred from marketing substrings such as `120GB` in the product name; smi `memory.total` decides.
- When EDAC speeds are missing, Grace DRAM uses the CPU-part table, then the x86 and AMD CPUID DRAM or HBM identity.
  Probed Stampede3 and LS6 classes often have EDAC DIMMs without `dimm_mem_speed`, so CPU identity is the primary DRAM path there.
- CPU FLOPS come from procfs and cpufreq.

GPU names match in this order: `GH200`, then `GB200` / `B200`, then `RTX PRO 6000` / `GB202`, then the H100 and A100 variant rows in table order.
An H100 or A100 row matches when the name holds the family, the form token after it (case-insensitive) and, for A100 bandwidth, a `memory.total` inside the row's band.
An H100 or A100 name that matches no row gets SM count 0 and bandwidth 0 (ceiling unknown).
Inventory fixtures live under `tests/fixtures/{stampede3,ls6,vista,horizon}_lspci_profiles/`.

### Peak constants

The identity tables hold only allowlisted datasheet or TACC values for Horizon, Vista, Stampede3 and Lonestar6; nothing is invented for other parts.

| Identity                                                          | Peak key                                  | Value                                   |
| ----------------------------------------------------------------- | ----------------------------------------- | --------------------------------------- |
| GPU name contains `GB200` / `B200`                                | `gpu_peak_mem_bw_bytes_per_s` per GPU     | `8e12` B/s (HBM3e)                      |
| GPU name `GB200` / `B200`                                         | SM count for smi FLOPS fallback           | `148`                                   |
| GPU name contains `GH200`                                         | SM count for smi FLOPS fallback           | `132`                                   |
| `GH200`, `memory.total` < 140000 MiB                              | `gpu_peak_mem_bw_bytes_per_s` per GPU     | `4e12` B/s (HBM3; Vista `97871`)        |
| `GH200`, `memory.total` >= 140000 MiB                             | `gpu_peak_mem_bw_bytes_per_s` per GPU     | `4.9e12` B/s (HBM3e)                    |
| GPU name contains `GH200`                                         | `gpu_peak_io_link_bw_bytes_per_s` per GPU | `900e9` B/s (NVLink-C2C)                |
| `H100` then `NVL` (H100 NVL)                                      | SM / HBM per GPU                          | `0` (no published count) / `3.9e12` B/s |
| `H100` then `PCIe` (H100 PCIe)                                    | SM / HBM per GPU                          | `114` / `2e12` B/s                      |
| `H100` then `HBM3` (`NVIDIA H100 80GB HBM3`, SXM)                 | SM / HBM per GPU                          | `132` / `3.35e12` B/s                   |
| Bare `NVIDIA H100` (Stampede3 SXM5 94GB)                          | SM / HBM per GPU                          | `132` / `3.35e12` B/s (H100 SXM)        |
| `A100` then `PCIE` or `SXM`, 30000 \<= `memory.total` < 60000 MiB | SM / HBM per GPU                          | `108` / `1.555e12` B/s (40GB)           |
| `A100` then `PCIE`, 60000 \<= `memory.total` < 100000 MiB         | SM / HBM per GPU                          | `108` / `1.935e12` B/s (80GB PCIe)      |
| `A100` then `SXM`, 60000 \<= `memory.total` < 100000 MiB          | SM / HBM per GPU                          | `108` / `2.039e12` B/s (80GB SXM)       |
| GPU name `RTX PRO 6000` / `GB202`                                 | SM / GDDR per GPU                         | `188` / `1.597e12` B/s                  |
| CPU part `0xd4f` (Grace)                                          | `cpu_peak_dram_bw_bytes_per_s`            | `512e9` B/s (LPDDR5X)                   |
| `SKYLAKE_X` (EDAC speed miss)                                     | DRAM                                      | `256e9` B/s (Stampede3 SKX)             |
| `CASCADE_LAKE`                                                    | DRAM                                      | `282e9` B/s (DDR4-2933 6ch x 2)         |
| `ICELAKE_SERVER`                                                  | DRAM                                      | `409.6e9` B/s (Stampede3 ICX)           |
| `SAPPHIRE_RAPIDS` + model `Max`                                   | `cpu_peak_hbm_bw_bytes_per_s`             | `3.2768e12` B/s (2 x 1638.4 GB/s)       |
| `SAPPHIRE_RAPIDS` (non-Max, such as 8468)                         | DRAM                                      | `614.4e9` B/s (DDR5-4800 8ch x 2)       |
| `AMD_MILAN`                                                       | DRAM                                      | `409.6e9` B/s (LS6 DDR4-3200)           |
| `AMD_GENOA`                                                       | DRAM                                      | `921.6e9` B/s (2 x 12ch DDR5-4800)      |
| `AMD_TURIN`                                                       | DRAM                                      | `1.228e12` B/s (2 x 614 GB/s AMD 9555)  |

### Verify peaks for a job

Select `host_data` by host and time window, never by `jid` alone (host rows often carry no accounting jid):

```sql
WITH j AS (
  SELECT host_list[1] AS host0,
         COALESCE(telemetry_first_time, start_time) AS t0,
         COALESCE(telemetry_last_time, end_time) AS t1
  FROM job_data WHERE jid = '<JID>'
)
SELECT hd.event, COUNT(*) AS n, MIN(hd.value) AS vmin, MAX(hd.value) AS vmax
FROM host_data hd CROSS JOIN j
WHERE hd.host = j.host0
  AND hd.time >= j.t0 AND hd.time <= j.t1
  AND hd.type IN ('host_roofline_peak', 'roofline_hw_peak')
  AND hd.event LIKE '%peak%'
GROUP BY 1 ORDER BY 1;
```

`<JID>` is the Slurm job id.

## Alternatives and trade-offs

- A PMU library would give one event namespace across vendors, but it adds a link dependency and programs counters behind the monitor's back; direct perf keeps every event row verified per class.
- MSR access would reach counters perf does not expose, but it needs raw device access and bypasses kernel multiplexing.
- Leaving a set that does not fit to the kernel's rotation would give scaled estimates of every key every collect, at the cost of a rotation timer on every CPU of the PMU at the default 1 ms interval.
  Self-rotation moves that cost to a few ioctls and group reads per CPU per collect, with no timer, and a rotated key reads one collect in G, which the consumer bridges; a site that prefers the kernel's rotation raises the PMU's interval and runs `full` or `auto`.
  Genoa and Turin avoid the trade-off by counting on the `amd_umc` PMUs, whose two events fit each PMU's four counters.
- Leaving out the keys that do not fit (`DISABLED`) would cost no ioctls, but those keys would carry no data at all.
- Allowlisted peak constants are exact for the listed parts and absent elsewhere; probing or guessing other parts would publish wrong ceilings.

## Related

- [Monitor daemon design](design.md)
- [Source modules](../reference/source-modules.md)
- [Metrics reference](../METRICS_REFERENCE.md)
- [Legacy formats](../reference/legacy-formats.md)
- [Run a correctness campaign](../how-to/run-correctness-campaign.md)

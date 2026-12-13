/* arm_core_perf - Grace / aarch64 core PMU reader for host_cpu_hw (direct perf, scaled).
 *
 * Nine events per CPU on the armv8_pmuv3 PMU type read from sysfs. Resolution per event (O12):
 * sysfs events/<name> first, then a MIDR-keyed raw-code table (one row today: Arm Neoverse V2),
 * else skipped with one journal line naming the MIDR. Every resolved event opens in every
 * cpu_counter_mode through the rotation helper (perf_util_rotate): always-on events one fd each,
 * the others in perf groups that each fit the general counters left over, one group counting per
 * collect. reduced keeps cycles, instructions, FP_FIXED_OPS_SPEC and FP_SCALE_OPS_SPEC always on
 * and rotates the other five; full keeps cycles and instructions always on and rotates the other
 * seven with FP_FIXED and FP_SCALE in one group. full with a raised mux interval, or a core whose
 * general counter count is unknown, opens the whole set always on (the kernel multiplexes it).
 * Reads scale by enabled / running (nvidia-powerd shares the PMU) and, in a rotated group, by the
 * wall time since its previous active collect; a rotated-out event reads ROTATED_OUT. Each
 * collect feeds the runtime contention verdict (perf_util_contention); in reduced, a CPU whose
 * counters another program takes reports FP_FIXED / FP_SCALE PMU_CONTENDED. */
#ifndef ARM_CORE_PERF_H
#define ARM_CORE_PERF_H

#include "cpu_counter_mode.h"
#include "perf_util.h"
#include "perf_util_contention.h"
#include "perf_util_rotate.h"

enum arm_core_event {
  ARM_CORE_CYC = 0,
  ARM_CORE_INS,
  ARM_CORE_FP_DP,
  ARM_CORE_FP_SP,
  ARM_CORE_FP_HP,
  ARM_CORE_FP_FIXED,
  ARM_CORE_FP_SCALE,
  ARM_CORE_SVE_INT8,
  ARM_CORE_SVE_INT16,
  ARM_CORE_NEVENTS
};

/* 1 when event @p e is always on in reduced (cycles, instructions and the two events
 * arm_est_flops sums); in full only cycles and instructions are. */
static inline int arm_core_event_in_reduced(int e)
{
  return e == ARM_CORE_CYC || e == ARM_CORE_INS || e == ARM_CORE_FP_FIXED || e == ARM_CORE_FP_SCALE;
}

/** Scaled lifetime per event for one CPU; have[e] is 1 when event e is open on that CPU.
 *
 * life[e] is the lifetime as of the event's last measured collect: it only grows and keeps its
 * value while the event's group is rotated out. measured[e] is 1 once the event read OK on this
 * CPU since begin. group[e] is the event's rotation group (0..G-1) or PERF_ROTATE_ALWAYS_ON
 * (always on, or not open).
 *
 * D6 PMU sharing, lifetimes in ns summed over the events read this collect: enabled
 * time, running time (on a counter), and solo time = enabled x the share each event would run if
 * the monitor were the only PMU user (cycle event on the dedicated counter: all of it; general
 * events: min(1, general counters / general events counting at once)). running < solo means
 * another program holds counters. have_times: any event open; have_solo: the core's counter count
 * is known (MIDR row). */
struct arm_core_counts {
  unsigned long long life[ARM_CORE_NEVENTS];
  unsigned char have[ARM_CORE_NEVENTS];
  /* enum stats_sentinel per event: OK when life[] is this interval's reading, else why not
   * (open errno or unnamed event, read failure, NOT_SCHEDULED, COUNTER_RESET, ROTATED_OUT). */
  unsigned char code[ARM_CORE_NEVENTS];
  unsigned char measured[ARM_CORE_NEVENTS];
  signed char group[ARM_CORE_NEVENTS];
  unsigned long long pmu_enabled_ns;
  unsigned long long pmu_running_ns;
  unsigned long long pmu_solo_ns;
  unsigned char have_times;
  unsigned char have_solo;
};

/** The begin's rotation plan: G (1 when nothing rotates) and each event's group, as in
 * struct arm_core_counts. */
struct arm_core_plan {
  int groups;
  int group[ARM_CORE_NEVENTS];
};

/** Requested mode, contention settings, injectable paths and perf calls; NULL / 0 fields (or a
 * NULL cfg) use the real system, mode auto and the contention defaults. contention.gate and
 * contention.mode_note are set by begin from the resolved mode. */
struct arm_core_perf_cfg {
  const char *devices_dir;    /* /sys/bus/event_source/devices */
  const char *midr_path;      /* /sys/devices/system/cpu/cpu0/regs/identification/midr_el1 */
  const char *cpuinfo_path;   /* /proc/cpuinfo ("CPU implementer" / "CPU part" fallback) */
  perf_group_open_fn open_fn; /* perf_group_open_cpu */
  perf_ioctl_fn ioctl_fn;     /* perf_ioctl_cpu: group enable / disable */
  perf_clock_fn now_ns;       /* CLOCK_MONOTONIC: wall scaling of rotated groups */
  enum cpu_counter_mode mode; /* requested mode; AUTO resolves at begin */
  long long tick_ns; /* timer tick; 0 = clock_getres(CLOCK_MONOTONIC_COARSE), < 0 unknown */
  struct pmu_contention_cfg contention; /* window, threshold, hold; clock and /proc root (tests) */
};

/** sysfs event name of @p ev (e.g. "fp_dp_spec"); NULL when out of range. */
const char *arm_core_perf_event_name(int ev);

/**
 * MIDR of CPU 0 from @p midr_path (e.g. "0x00000000410fd4f0"), else rebuilt from
 * @p cpuinfo_path "CPU implementer" / "CPU part" (implementer << 24 | part << 4).
 * @return 0 and *midr on success, -1 when neither source parses.
 */
int arm_core_perf_read_midr(const char *midr_path, const char *cpuinfo_path,
                            unsigned long long *midr);

/**
 * Resolves the nine events: attrs[e] / ok[e] per event. *midr_out is the MIDR used for the
 * table (0 when unreadable).
 * @return number of events resolved, or -1 when no armv8_pmuv3 PMU exists under devices_dir.
 */
int arm_core_perf_resolve(const struct arm_core_perf_cfg *cfg,
                          struct perf_event_attr attrs[ARM_CORE_NEVENTS], int ok[ARM_CORE_NEVENTS],
                          unsigned long long *midr_out);

/**
 * REDUCED or FULL for cfg->mode: REDUCED and FULL come back unchanged; AUTO is FULL only when the
 * armv8_pmuv3 PMU's mux interval is above the kernel default (one timer tick, at least 1 ms),
 * else REDUCED. An unreadable interval or tick (or no armv8_pmuv3 PMU) gives REDUCED and one
 * warning.
 */
enum cpu_counter_mode arm_core_perf_resolve_mode(const struct arm_core_perf_cfg *cfg);

/**
 * Resolves the mode, plans the rotation groups and opens every resolved event on CPUs
 * 0..ncpus-1 (startup / SIGHUP only), registering the rotator as the core rotator
 * (perf_rotate_set_core). Logs one verdict line (mode, interval, general events always on and
 * rotated against the counters: fits / rotated <G> / opened). A failed open logs once per event
 * (not per CPU) and leaves that key at its sentinel.
 * @return 0 when at least one counter is open, -1 otherwise (state cleaned up).
 */
int arm_core_perf_begin(int ncpus, const struct arm_core_perf_cfg *cfg);

/** 1 after a successful begin. */
int arm_core_perf_ready(void);

/** The mode the last successful begin resolved (REDUCED or FULL); AUTO when not ready. */
enum cpu_counter_mode arm_core_perf_mode(void);

/** The current plan (the last successful begin's, or a holder re-plan's) into @p out (G 1 and
 * every event always on when not ready). */
void arm_core_perf_plan(struct arm_core_plan *out);

/** Reads the CPU's always-on events and its active group (scaled), feeds the contention verdict
 * with the always-on and active-group general events and returns the lifetimes in @p out;
 * rotated-out events carry ROTATED_OUT. In reduced, a gated CPU's FP_FIXED / FP_SCALE that read
 * OK or are rotated out carry PMU_CONTENDED. The collect right after a holder re-plan reads
 * nothing: every event is READ_FAILED and its next read spans the gap. */
void arm_core_perf_collect_cpu(int cpu, struct arm_core_counts *out);

/** Node hook after every CPU of a collect: the contention verdict, the outside-holder budget and
 * the WARN / INFO (pmu_contention_tick). In reduced, a budget that changes the partition reopens
 * the core groups (warn / gate state kept) and asks for a stats header
 * (stats_format_request_header); full (the packaged default) keeps its plan beside any holder,
 * GB200 nvidia-powerd included, and the WARN names the lost counter time.
 * @return the node change (NONE when not ready). */
enum pmu_contention_change arm_core_perf_contention_tick(void);

/** 1 once after a holder re-plan changed the plan (the caller republishes the schema G from
 * arm_core_perf_plan), else 0. */
int arm_core_perf_take_replan(void);

/** Closes every fd and frees state (safe to call repeatedly). */
void arm_core_perf_cleanup(void);

#endif

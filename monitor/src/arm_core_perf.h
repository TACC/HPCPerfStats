/* arm_core_perf - Grace / aarch64 core PMU reader for host_cpu_hw (direct perf, scaled).
 *
 * Nine events per CPU, each its own fd (no groups) on the armv8_pmuv3 PMU type read from sysfs.
 * Resolution per event (O12): sysfs events/<name> first, then a MIDR-keyed raw-code table (one
 * row today: Arm Neoverse V2), else skipped with one journal line naming the MIDR. Reads use
 * perf_read_scaled (enabled/running scaling; nvidia-powerd shares the PMU). cpu_counter_mode
 * picks the set: full opens all nine; reduced opens cycles, instructions, FP_FIXED_OPS_SPEC and
 * FP_SCALE_OPS_SPEC, and the other five events read DISABLED. Each collect feeds the runtime
 * contention verdict (perf_util_contention); in reduced, a CPU whose counters another program
 * takes reports FP_FIXED / FP_SCALE PMU_CONTENDED. */
#ifndef ARM_CORE_PERF_H
#define ARM_CORE_PERF_H

#include "cpu_counter_mode.h"
#include "perf_util.h"
#include "perf_util_contention.h"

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

/* 1 when event @p e is in the reduced set (cycles, instructions and the two events arm_est_flops
 * sums); every event is in the full set. */
static inline int arm_core_event_in_reduced(int e)
{
  return e == ARM_CORE_CYC || e == ARM_CORE_INS || e == ARM_CORE_FP_FIXED || e == ARM_CORE_FP_SCALE;
}

/** Scaled lifetime per event for one CPU; have[e] is 1 when event e is open on that CPU.
 *
 * D6 PMU sharing (Phase 1b), lifetimes in ns summed over the CPU's open events: enabled time,
 * running time (on a counter), and solo time = enabled x the share each event would run if the
 * monitor were the only PMU user (cycle event on the dedicated counter: all of it; general events:
 * min(1, general counters / open general events)). running < solo means another program holds
 * counters. have_times: any event open; have_solo: the core's counter count is known (MIDR row). */
struct arm_core_counts {
  unsigned long long life[ARM_CORE_NEVENTS];
  unsigned char have[ARM_CORE_NEVENTS];
  /* enum stats_sentinel per event: OK when life[] is this interval's reading, else why not
   * (open errno or unnamed event, read failure, NOT_SCHEDULED, COUNTER_RESET). */
  unsigned char code[ARM_CORE_NEVENTS];
  unsigned long long pmu_enabled_ns;
  unsigned long long pmu_running_ns;
  unsigned long long pmu_solo_ns;
  unsigned char have_times;
  unsigned char have_solo;
};

/** Requested mode, contention settings, injectable paths and open function; NULL / 0 fields (or a
 * NULL cfg) use the real system, mode auto and the contention defaults. contention.gate and
 * contention.mode_note are set by begin from the resolved mode. */
struct arm_core_perf_cfg {
  const char *devices_dir;    /* /sys/bus/event_source/devices */
  const char *midr_path;      /* /sys/devices/system/cpu/cpu0/regs/identification/midr_el1 */
  const char *cpuinfo_path;   /* /proc/cpuinfo ("CPU implementer" / "CPU part" fallback) */
  perf_open_fn open_fn;       /* perf_open_cpu */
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
 * Resolves the mode and opens the mode's resolved events on CPUs 0..ncpus-1 (startup / SIGHUP
 * only); events outside the mode are not opened and read DISABLED. Logs one verdict line (mode,
 * interval, general events against counters: fits / will rotate). A failed open logs once per
 * event (not per CPU) and leaves that key at its sentinel.
 * @return 0 when at least one counter is open, -1 otherwise (state cleaned up).
 */
int arm_core_perf_begin(int ncpus, const struct arm_core_perf_cfg *cfg);

/** 1 after a successful begin. */
int arm_core_perf_ready(void);

/** The mode the last successful begin resolved (REDUCED or FULL); AUTO when not ready. */
enum cpu_counter_mode arm_core_perf_mode(void);

/** Reads the CPU's open counters (scaled), feeds the contention verdict and returns the lifetimes
 * in @p out; in reduced, a gated CPU's FP_FIXED / FP_SCALE that read OK carry PMU_CONTENDED. */
void arm_core_perf_collect_cpu(int cpu, struct arm_core_counts *out);

/** Node hook after every CPU of a collect: logs the contention WARN / INFO (pmu_contention_tick).
 * @return the node change (NONE when not ready). */
enum pmu_contention_change arm_core_perf_contention_tick(void);

/** Closes every fd and frees state (safe to call repeatedly). */
void arm_core_perf_cleanup(void);

#endif

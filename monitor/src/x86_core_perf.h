/* x86_core_perf - Intel / AMD core PMU reader for host_cpu_hw (direct perf, scaled).
 *
 * One fd per event per CPU (no groups, never pinned) on the sysfs `cpu` PMU, opened at begin /
 * SIGHUP only and read through perf_read_scaled (enabled/running scaling, kernel multiplexing).
 * Events resolve per class: sysfs events/<name> first (instructions, cpu-cycles, ref-cycles), then a
 * processor_t raw-code table verified on hardware; an event the class has no row for is skipped
 * and its key emits NOT_PRESENT. Each row event belongs to the reduced set, the full set or both
 * (cpu_counter_mode); an event the resolved mode leaves out is not opened and emits DISABLED.
 * Same accumulator shape as arm_core_perf: software lifetimes that only grow, so failed reads and
 * re-seeds bridge. Each collect feeds the runtime contention verdict (perf_util_contention); in
 * reduced, a CPU whose counters another program takes reports its FLOP events PMU_CONTENDED. */
#ifndef X86_CORE_PERF_H
#define X86_CORE_PERF_H

#include "cpu_counter_mode.h"
#include "cpuid.h"
#include "perf_util.h"
#include "perf_util_contention.h"

enum x86_core_event {
  X86_CORE_INSTRUCTIONS = 0, /* sysfs "instructions" (Intel fixed counter 0) */
  X86_CORE_CYCLES,           /* sysfs "cpu-cycles" */
  X86_CORE_REF_CYCLES,       /* sysfs "ref-cycles" (Intel; absent on Genoa) */
  X86_CORE_FP_SCALAR_DOUBLE, /* Intel 0xc7/0x01 */
  X86_CORE_FP_SCALAR_SINGLE, /* Intel 0xc7/0x02 */
  X86_CORE_FP_128B_DOUBLE,   /* Intel 0xc7/0x04 */
  X86_CORE_FP_128B_SINGLE,   /* Intel 0xc7/0x08 */
  X86_CORE_FP_256B_DOUBLE,   /* Intel 0xc7/0x10 */
  X86_CORE_FP_256B_SINGLE,   /* Intel 0xc7/0x20 */
  X86_CORE_FP_512B_DOUBLE,   /* Intel 0xc7/0x40 */
  X86_CORE_FP_512B_SINGLE,   /* Intel 0xc7/0x80 */
  X86_CORE_FP_1_FLOP,        /* Intel 0xc7/0x03: scalar single + double (reduced) */
  X86_CORE_FP_4_FLOPS,       /* Intel 0xc7/0x18: 128b single + 256b double (reduced) */
  X86_CORE_FP_8_FLOPS,       /* Intel 0xc7/0x60: 256b single + 512b double (reduced) */
  X86_CORE_AMD_RET_INSTR,    /* AMD 0xc0 */
  X86_CORE_AMD_FLOPS,        /* AMD 0x03: umask 0xff on Zen3/Zen4, 0x0f on Zen5 (kernel pairs) */
  X86_CORE_AMD_FLOPS_DP_PD,  /* Zen5 0x03/0xaf packed double */
  X86_CORE_AMD_FLOPS_DP_SD,  /* Zen5 0x03/0x8f scalar double */
  X86_CORE_NEVENTS
};

/* FLOPs per count of event @p e for fp_ops_retired: Intel FP_ARITH counts an FMA twice and a
 * packed op once per lane; AMD event 0x03 already counts FLOPs. 0 = not a FLOP event. The reader
 * (contention gating) and the publisher (fp_ops_retired) share this one definition. */
static inline unsigned int x86_core_event_flop_weight(int e)
{
  switch (e) {
  case X86_CORE_FP_SCALAR_DOUBLE:
  case X86_CORE_FP_SCALAR_SINGLE:
  case X86_CORE_FP_1_FLOP:
  case X86_CORE_AMD_FLOPS:
    return 1;
  case X86_CORE_FP_128B_DOUBLE:
    return 2;
  case X86_CORE_FP_128B_SINGLE:
  case X86_CORE_FP_256B_DOUBLE:
  case X86_CORE_FP_4_FLOPS:
    return 4;
  case X86_CORE_FP_256B_SINGLE:
  case X86_CORE_FP_512B_DOUBLE:
  case X86_CORE_FP_8_FLOPS:
    return 8;
  case X86_CORE_FP_512B_SINGLE:
    return 16;
  default:
    return 0;
  }
}

/* x86_core_perf_resolve output per event. */
enum x86_core_resolved {
  X86_CORE_EV_ABSENT = 0, /* the class has no row entry and sysfs names none */
  X86_CORE_EV_SELECTED,   /* in the resolved mode's set: opened at begin */
  X86_CORE_EV_MASKED,     /* in the class row, but not in the resolved mode: DISABLED */
};

/** Scaled lifetime per event for one CPU (same shape as arm_core_counts). have[e]: event e is
 * open on that CPU; code[e]: enum stats_sentinel, OK when life[e] is this interval's reading;
 * selected[e]: e is in the resolved mode's set (open or failed); mode: the resolved mode (REDUCED
 * or FULL; AUTO when the reader is not ready). D6 sharing: enabled / running / solo-expected ns
 * summed over the CPU's open events; solo uses the counters free to the monitor (have_solo 0
 * when unknown). */
struct x86_core_counts {
  unsigned long long life[X86_CORE_NEVENTS];
  unsigned char have[X86_CORE_NEVENTS];
  unsigned char code[X86_CORE_NEVENTS];
  unsigned char selected[X86_CORE_NEVENTS];
  unsigned char mode;
  unsigned long long pmu_enabled_ns;
  unsigned long long pmu_running_ns;
  unsigned long long pmu_solo_ns;
  unsigned char have_times;
  unsigned char have_solo;
};

/** Requested mode, counter budget, contention settings and injectable paths; NULL / 0 fields (or a
 * NULL cfg) use the real system and the defaults. The mux interval is read from
 * <devices_dir>/cpu/perf_event_mux_interval_ms. contention.gate and contention.mode_note are set by
 * begin from the resolved mode. */
struct x86_core_perf_cfg {
  const char *devices_dir;       /* /sys/bus/event_source/devices */
  perf_open_fn open_fn;          /* perf_open_cpu */
  enum cpu_counter_mode mode;    /* requested mode; AUTO resolves at begin */
  unsigned int gp_counters;      /* general counters per CPU (CPUID n_pmcs); 0 = the row's count */
  const char *nmi_watchdog_path; /* /proc/sys/kernel/nmi_watchdog */
  long long tick_ns; /* timer tick; 0 = clock_getres(CLOCK_MONOTONIC_COARSE), < 0 unknown */
  struct pmu_contention_cfg contention; /* window, threshold, hold; clock and /proc root (tests) */
};

/** Event name used in logs ("cycles", "fp_1_flop", ...); NULL out of range. */
const char *x86_core_perf_event_name(int ev);

/**
 * REDUCED or FULL for cfg->mode: REDUCED and FULL come back unchanged; AUTO is FULL only when the
 * `cpu` PMU's mux interval is above the kernel default (one timer tick, at least 1 ms), else
 * REDUCED. An unreadable or invalid interval or tick gives REDUCED and one warning.
 */
enum cpu_counter_mode x86_core_perf_resolve_mode(const struct x86_core_perf_cfg *cfg);

/**
 * Resolves the events of class @p proc on the `cpu` PMU under cfg->devices_dir for cfg->mode
 * (AUTO resolves first): attrs[e] for every selected event and ok[e] (enum x86_core_resolved).
 * @return number of selected events, or -1 when the `cpu` PMU is missing.
 */
int x86_core_perf_resolve(processor_t proc, const struct x86_core_perf_cfg *cfg,
                          struct perf_event_attr attrs[X86_CORE_NEVENTS], int ok[X86_CORE_NEVENTS]);

/**
 * Resolves the mode, opens every selected event on CPUs 0..ncpus-1 (startup / SIGHUP only) and
 * logs one verdict line: general slots needed against the counters free to the monitor (NMI
 * watchdog counted), plus a warning when reduced still rotates on a CPU with fewer counters than
 * its row. A failed open logs once per event and leaves that event's code at perf_open_sentinel(errno);
 * masked events keep DISABLED.
 * @return 0 when at least one counter is open, -1 otherwise (state cleaned up).
 */
int x86_core_perf_begin(int ncpus, processor_t proc, const struct x86_core_perf_cfg *cfg);

/** 1 after a successful begin. */
int x86_core_perf_ready(void);

/** The mode the last successful begin resolved (REDUCED or FULL); AUTO when not ready. */
enum cpu_counter_mode x86_core_perf_mode(void);

/** Reads the CPU's open counters (scaled), feeds the contention verdict and returns the lifetimes
 * in @p out; in reduced, a gated CPU's FLOP events that read OK carry PMU_CONTENDED. */
void x86_core_perf_collect_cpu(int cpu, struct x86_core_counts *out);

/** Node hook after every CPU of a collect: logs the contention WARN / INFO (pmu_contention_tick).
 * @return the node change (NONE when not ready). */
enum pmu_contention_change x86_core_perf_contention_tick(void);

/** Closes every fd and frees state (safe to call repeatedly). */
void x86_core_perf_cleanup(void);

#endif

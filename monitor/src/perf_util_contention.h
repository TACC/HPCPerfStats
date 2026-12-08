/* perf_util_contention - runtime verdict on core PMU counters taken by another program.
 *
 * Portable C shared by x86_core_perf and arm_core_perf. Each collect a reader feeds one sample per
 * CPU: this collect's enabled / running time of its open general-slot events and of its FLOP
 * events (perf_read_scaled's own deltas, no extra syscall). A ratio is running / (enabled x solo
 * share), so the monitor's own rotation reads about 1 and only time lost to other programs
 * lowers it. Two per-CPU machines with the same window / threshold / hold:
 *   - warn: the general-slot ratio; runs in every mode; the node WARN / INFO come from it.
 *   - gate: runs only when the reader's effective mode is reduced; a collect counts toward the
 *     gate only when the general-slot AND the FLOP ratio are below the threshold, and the CPU
 *     leaves it after both stay at or above it for the hold (or when the warn state clears, so
 *     a gate never stands without a warn).
 * A machine turns on after `window` consecutive contended collects and off after `hold` seconds
 * of uncontended collects (monotonic clock). The first measured collect after begin sets both
 * states directly. The node WARN / INFO limit (one each per hour) and the suppressed-enter count
 * live outside the per-reader state, so a SIGHUP re-begin keeps them. */
#ifndef PERF_UTIL_CONTENTION_H
#define PERF_UTIL_CONTENTION_H

#include <stddef.h>

#include "cpu_counter_mode.h"
#include "perf_util.h"

#define PMU_CONTENTION_WINDOW_DEFAULT 10 /* collects */
#define PMU_CONTENTION_WINDOW_MAX 1000
#define PMU_CONTENTION_THRESHOLD_DEFAULT 0.9 /* fraction of the solo share */
#define PMU_CONTENTION_HOLD_DEFAULT_S 600.0  /* seconds; effective hold >= sample_freq_slow */

/** Monotonic clock in ns; injectable for tests. */
typedef long long (*pmu_contention_clock_fn)(void);

/** Effective hold in seconds: an explicit @p conf_hold_s (> 0) at or above @p slow_s as given;
 * otherwise max(PMU_CONTENTION_HOLD_DEFAULT_S, @p slow_s). *@p floored (may be NULL) is set to 1
 * when an explicit value was raised (the caller logs one WARN). */
static inline double pmu_contention_effective_hold(double conf_hold_s, double slow_s, int *floored)
{
  double floor_s = slow_s > PMU_CONTENTION_HOLD_DEFAULT_S ? slow_s : PMU_CONTENTION_HOLD_DEFAULT_S;

  if (floored != NULL)
    *floored = conf_hold_s > 0.0 && conf_hold_s < slow_s;
  return (conf_hold_s > 0.0 && conf_hold_s >= slow_s) ? conf_hold_s : floor_s;
}

struct pmu_contention_cfg {
  int window;                       /* collects; <= 0 = default */
  double threshold;                 /* fraction of solo; <= 0 or > 1 = default */
  double hold_s;                    /* seconds; <= 0 = default */
  int gate;                         /* 1: effective mode reduced, run the gate machine */
  const char *mode_note;            /* WARN tail naming the mode and what it does */
  pmu_contention_clock_fn clock_ns; /* NULL = CLOCK_MONOTONIC */
  const char *proc_root;            /* holder scan root; NULL = /proc */
};

/** One CPU's times this collect (ns) and its solo share (0 = unknown: no verdict). */
struct pmu_contention_sample {
  unsigned long long gp_enabled;
  unsigned long long gp_running;
  unsigned long long flop_enabled;
  unsigned long long flop_running;
  double solo_share;
};

enum pmu_contention_change {
  PMU_CONTENTION_NONE = 0,
  PMU_CONTENTION_ENTER, /* the first CPU turned contended */
  PMU_CONTENTION_LEAVE, /* the last contended CPU cleared */
};

/** Node result of one collect (pmu_contention_node_update). */
struct pmu_contention_node {
  enum pmu_contention_change change;
  int contended_cpus; /* warn machine on */
  int gated_cpus;     /* gate machine on */
  int ncpus;
  double min_ratio; /* lowest general-slot ratio among contended CPUs measured this collect */
  int seeded;       /* the change came from the first measured collect after begin */
};

struct pmu_contention;

/** WARN tail naming what the resolved mode @p eff does about contention: reduced gates the FLOP
 * keys; full leaves the counters as they are, and says why when @p requested was auto (the mux
 * interval @p m above the kernel default). */
void pmu_contention_mode_note(enum cpu_counter_mode eff, enum cpu_counter_mode requested,
                              const struct perf_mux *m, char *buf, size_t cap);

/** Per-reader state for @p ncpus CPUs (begin); NULL when ncpus <= 0 or out of memory. */
struct pmu_contention *pmu_contention_new(int ncpus, const struct pmu_contention_cfg *cfg);

/** Frees the per-reader state (cleanup; NULL is a no-op). The log limit is kept. */
void pmu_contention_free(struct pmu_contention *pc);

/** Steps CPU @p cpu's machines with this collect's sample; a sample without enabled time or
 * without a solo share changes nothing. @return 1 when the CPU's FLOP keys are gated now. */
int pmu_contention_feed(struct pmu_contention *pc, int cpu, const struct pmu_contention_sample *s);

/** 1 when CPU @p cpu's warn / gate machine is on (0 for a NULL pc or a bad cpu). */
int pmu_contention_cpu_warned(const struct pmu_contention *pc, int cpu);
int pmu_contention_cpu_gated(const struct pmu_contention *pc, int cpu);

/** Node result after every CPU of this collect was fed; clears the per-collect marks. */
void pmu_contention_node_update(struct pmu_contention *pc, struct pmu_contention_node *out);

/**
 * pmu_contention_node_update plus logging: on ENTER one WARN (`<who>: PMU counters shared on
 * ...; possible holders: ...; <mode_note>`, holder scan only when the WARN is logged), on LEAVE
 * one INFO, each at most once per MONITOR_RELEASE_HOURLY_SEC. An ENTER inside the limit is not
 * logged and counts in the release counter MONITOR_REL_FAIL_PMU_CONTENTION; the LEAVE of such an
 * episode logs nothing. @return the node change.
 */
enum pmu_contention_change pmu_contention_tick(struct pmu_contention *pc, const char *who);

/** Clears the log limit and its episode state (unit tests only). */
void pmu_contention_rate_reset_for_test(void);

#endif

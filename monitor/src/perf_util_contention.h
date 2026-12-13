/* perf_util_contention - runtime verdict on core PMU counters taken by another program.
 *
 * Portable C shared by x86_core_perf and arm_core_perf. Each collect a reader feeds one sample per
 * CPU: this collect's enabled / running time of its always-on and active-group general-slot
 * events and of its FLOP-total members (the scaled reads' own deltas, no extra syscall); a
 * rotated-out group feeds nothing. A ratio is running / (enabled x solo share), where the solo
 * share is that of the set counting now (always-on plus the active group against the free
 * counters), so the monitor's own rotation reads about 1 and only time lost to other programs
 * lowers it. Two per-CPU machines with the same window / threshold / hold:
 *   - warn: the general-slot ratio; runs in every mode; the node WARN / INFO come from it.
 *   - gate: runs only when the reader's effective mode is reduced; a collect counts toward the
 *     gate only when the general-slot AND the FLOP ratio are below the threshold, and the CPU
 *     leaves it after both stay at or above it for the hold (or when the warn state clears, so
 *     a gate never stands without a warn).
 * A machine turns on after `window` consecutive contended collects and off after `hold` seconds
 * of uncontended collects (monotonic clock). The first measured collect after begin sets both
 * states directly. The node WARN / INFO limit (one each per hour) and the suppressed-enter count
 * live outside the per-reader state, so a SIGHUP re-begin keeps them.
 *
 * Outside-holder budget (a reader that passes free_counters and a replan hook): on ENTER the
 * counters left beside the holder are floor(m + free - m / s) (pmu_contention_budget); when that
 * is below the counters the current plan uses, the reader re-plans its groups for it (a reopen;
 * the warn / gate machines here carry across). The budget is restored only when the holder scan
 * finds no other perf_event holder while no CPU is contended (one scan per hold). At most one
 * re-plan per hold. No re-plan in cpu_counter_mode full, which keeps its plan beside any holder
 * (the WARN names the counter time the monitor loses), nor when the holder alone overflows the
 * counters (budget below 1: the kernel's rotation is the holder's). */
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

/** Re-plans the reader's core groups for @p counters general counters (a holder budget, or the
 * free counters on restore). @return 1 when the groups were reopened with a new partition, 0 when
 * the partition is unchanged, -1 when no plan fits or the reopen failed (the current plan stays). */
typedef int (*pmu_contention_replan_fn)(unsigned int counters);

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
  unsigned int free_counters;       /* general counters free with no holder; 0 = no budget */
  int keep_plan;                    /* full: no budget re-plan beside any holder (data loss) */
  pmu_contention_replan_fn replan;  /* NULL = no holder budget */
};

/** One CPU's times this collect (ns) over its always-on and active-group general-slot events, the
 * general slots those events take, and the solo share of that set (0 = unknown: no verdict). */
struct pmu_contention_sample {
  unsigned long long gp_enabled;
  unsigned long long gp_running;
  unsigned long long flop_enabled;
  unsigned long long flop_running;
  double solo_share;
  unsigned int slots;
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
  /* Running / solo-expected time summed over every general-slot fd fed this collect (1 when
   * nothing was fed), and the most general slots one CPU fed. */
  double share;
  unsigned int own_slots;
};

struct pmu_contention;

/** Solo share of a set of @p active_slots general slots counting at once on @p free_counters
 * counters: min(1, free / active); 1 for no slots; 0 when the counter count is unknown. */
double pmu_contention_solo_share(unsigned int active_slots, unsigned int free_counters);

/** Counters left to the monitor beside an outside holder: floor(m + free - m / s), m =
 * @p own_slots, s = @p share (relative to solo), at most @p free_counters. A share within 1e-6 of
 * a whole step rounds to it, so ns rounding never costs a counter. @return the budget (>= 1), or 0
 * when the holder alone overflows the counters (m + free - m / s < 1) or an input is invalid. */
unsigned int pmu_contention_budget(unsigned int own_slots, unsigned int free_counters,
                                   double share);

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
 * pmu_contention_node_update plus the holder budget and logging: on ENTER the budget decision
 * (re-plan, or why not) and one WARN (`<who>: PMU counters shared on ...; possible holders: ...;
 * <mode_note>; <budget note>`, holder scan only when the WARN is logged), on LEAVE one INFO, each
 * at most once per MONITOR_RELEASE_HOURLY_SEC. An ENTER inside the limit is not logged and counts
 * in the release counter MONITOR_REL_FAIL_PMU_CONTENTION; the LEAVE of such an episode logs
 * nothing. While shrunk and no CPU is contended, one holder scan per hold; none found restores
 * the free counters (one INFO). @return the node change.
 */
enum pmu_contention_change pmu_contention_tick(struct pmu_contention *pc, const char *who);

/** Clears the log limit and its episode state (unit tests only). */
void pmu_contention_rate_reset_for_test(void);

#endif

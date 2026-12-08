/* perf_util_contention: the per-CPU warn and gate machines (window, threshold, hold, seeding),
 * the node ENTER / LEAVE result, and the logging limit (one WARN and one INFO per hour, kept
 * across a re-begin, suppressed enters counted). Driven by a fake monotonic clock; the log calls
 * are recorded here, and the holder scan reads a fake /proc tree. */
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "monitor_log.h"
#include "monitor_release_log.h"
#include "perf_util_contention.h"
#include "test_fake_perf.h"

#define SOLO 0.75
#define NS_PER_S 1000000000LL
#define HOUR_NS (3600LL * NS_PER_S)

static long long g_now;
static unsigned g_clock_calls;
static unsigned g_warns;
static unsigned g_infos;
static char g_last_warn[1024];
static char g_last_info[1024];
static char g_proc[512];

static long long fake_clock(void)
{
  g_clock_calls++;
  return g_now;
}

void monitor_log_warn(const char *fmt, ...)
{
  va_list ap;

  g_warns++;
  va_start(ap, fmt);
  vsnprintf(g_last_warn, sizeof(g_last_warn), fmt, ap);
  va_end(ap);
}

void monitor_log_info(const char *fmt, ...)
{
  va_list ap;

  g_infos++;
  va_start(ap, fmt);
  vsnprintf(g_last_info, sizeof(g_last_info), fmt, ap);
  va_end(ap);
}

void monitor_log_error(const char *fmt, ...)
{
  (void)fmt;
}

#ifdef DEBUG
void monitor_log_debug(const char *fmt, ...)
{
  (void)fmt;
}
#endif

static void reset_logs(void)
{
  g_warns = g_infos = 0;
  g_last_warn[0] = g_last_info[0] = '\0';
}

static struct pmu_contention *make(int ncpus, int gate, int window, double hold_s)
{
  struct pmu_contention_cfg cfg;

  memset(&cfg, 0, sizeof(cfg));
  cfg.window = window;
  cfg.threshold = 0.9;
  cfg.hold_s = hold_s;
  cfg.gate = gate;
  cfg.mode_note = gate ? "cpu_counter_mode reduced: FLOP keys publish PMU_CONTENDED on contended "
                         "CPUs"
                       : "cpu_counter_mode full: counters left as they are";
  cfg.clock_ns = fake_clock;
  cfg.proc_root = g_proc;
  return pmu_contention_new(ncpus, &cfg);
}

/* Feeds one collect with general-slot / FLOP ratios of solo (enabled 1000 ns each). */
static int feed(struct pmu_contention *pc, int cpu, double ratio_gp, double ratio_flop)
{
  struct pmu_contention_sample s;

  s.gp_enabled = 1000;
  s.gp_running = (unsigned long long)(ratio_gp * 1000.0 * SOLO + 0.5);
  s.flop_enabled = 1000;
  s.flop_running = (unsigned long long)(ratio_flop * 1000.0 * SOLO + 0.5);
  s.solo_share = SOLO;
  return pmu_contention_feed(pc, cpu, &s);
}

/* One collect on every CPU of @p pc with the same ratios, then the node tick. */
static enum pmu_contention_change collect(struct pmu_contention *pc, int ncpus, double gp,
                                          double flop)
{
  int cpu;

  for (cpu = 0; cpu < ncpus; cpu++)
    feed(pc, cpu, gp, flop);
  return pmu_contention_tick(pc, "test_perf");
}

/* A fake /proc with one perf fd holder ("perf", 2 fds) as pid 1, which is never the test itself. */
static void make_proc(void)
{
  char path[700];

  fake_sysfs_init(g_proc, sizeof(g_proc));
  fake_sysfs_write(g_proc, "1/comm", "perf\n");
  fake_sysfs_mkdir(g_proc, "1/fd");
  snprintf(path, sizeof(path), "%s/1/fd/3", g_proc);
  assert(symlink("anon_inode:[perf_event]", path) == 0);
  snprintf(path, sizeof(path), "%s/1/fd/4", g_proc);
  assert(symlink("anon_inode:[perf_event]", path) == 0);
}

static void fresh(void)
{
  pmu_contention_rate_reset_for_test();
  monitor_release_fail_reset_for_test();
  reset_logs();
  g_now = 0;
}

/* The first collect seeds; then window - 1 contended collects change nothing, the window-th turns
 * the CPU on (one ENTER), and noise inside the window restarts the count. */
static void test_window(void)
{
  struct pmu_contention *pc;
  int i;

  fresh();
  pc = make(1, 0, 4, 600.0);
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_NONE); /* seed: uncontended */
  for (i = 0; i < 3; i++)
    assert(collect(pc, 1, 0.5, 0.5) == PMU_CONTENTION_NONE);
  assert(collect(pc, 1, 0.95, 0.95) == PMU_CONTENTION_NONE); /* noise resets the run */
  for (i = 0; i < 3; i++)
    assert(collect(pc, 1, 0.5, 0.5) == PMU_CONTENTION_NONE);
  assert(!pmu_contention_cpu_warned(pc, 0));
  assert(collect(pc, 1, 0.5, 0.5) == PMU_CONTENTION_ENTER);
  assert(pmu_contention_cpu_warned(pc, 0));
  assert(g_warns == 1 && g_infos == 0);
  assert(strstr(g_last_warn, "test_perf: PMU counters shared on 1 of 1 CPUs (running 50% of solo "
                             "over 4 collects); possible holders: perf (2 perf fds); "
                             "cpu_counter_mode full: counters left as they are") != NULL);
  assert(collect(pc, 1, 0.5, 0.5) == PMU_CONTENTION_NONE);
  pmu_contention_free(pc);
}

/* On -> off only after the hold of uncontended collects (monotonic clock); a contended collect
 * inside the hold restarts it. Full: the INFO has no FLOP clause. */
static void test_hold(void)
{
  struct pmu_contention *pc;

  fresh();
  pc = make(1, 0, 2, 600.0);
  collect(pc, 1, 0.5, 0.5); /* seeded contended: ENTER */
  assert(pmu_contention_cpu_warned(pc, 0) && g_warns == 1);
  g_now = 10 * NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_NONE); /* hold starts */
  g_now += 599 * NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_NONE);
  assert(collect(pc, 1, 0.5, 0.5) == PMU_CONTENTION_NONE); /* restarts the hold */
  g_now += 2 * NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_NONE);
  g_now += 599 * NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_NONE);
  g_now += NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_LEAVE);
  assert(!pmu_contention_cpu_warned(pc, 0) && g_infos == 1);
  assert(strcmp(g_last_info, "test_perf: PMU counters free again (all CPUs at or above 90% "
                             "of solo for 600 s)\n") == 0);
  pmu_contention_free(pc);
}

/* A collect without enabled time (seeding read, reset) or without a solo share changes nothing
 * and does not break a contended run. */
static void test_unmeasured_collects_skipped(void)
{
  struct pmu_contention *pc;
  struct pmu_contention_sample zero = {0, 0, 0, 0, SOLO};
  struct pmu_contention_sample nosolo = {1000, 10, 1000, 10, 0.0};
  struct pmu_contention_node n;

  fresh();
  pc = make(1, 1, 3, 600.0);
  assert(pmu_contention_feed(pc, 0, &zero) == 0); /* no seeding from an unmeasured collect */
  pmu_contention_node_update(pc, &n);
  assert(n.change == PMU_CONTENTION_NONE);
  feed(pc, 0, 1.0, 1.0);
  pmu_contention_node_update(pc, &n);
  feed(pc, 0, 0.5, 0.5);
  assert(pmu_contention_feed(pc, 0, &zero) == 0);
  assert(pmu_contention_feed(pc, 0, &nosolo) == 0);
  feed(pc, 0, 0.5, 0.5);
  assert(!pmu_contention_cpu_warned(pc, 0));
  assert(feed(pc, 0, 0.5, 0.5) == 1);             /* third contended collect: warn and gate */
  assert(pmu_contention_feed(pc, 0, &zero) == 1); /* an unmeasured collect keeps the gate */
  assert(pmu_contention_feed(NULL, 0, &zero) == 0 && pmu_contention_feed(pc, 5, &zero) == 0);
  pmu_contention_free(pc);
}

/* Per-CPU states: counts and the minimum ratio of the contended CPUs; LEAVE only when the last
 * contended CPU clears. */
static void test_node_counts(void)
{
  struct pmu_contention *pc;
  struct pmu_contention_node n;

  fresh();
  pc = make(4, 1, 1, 60.0);
  feed(pc, 0, 0.3, 0.3);
  feed(pc, 1, 0.6, 0.6);
  feed(pc, 2, 0.6, 1.0); /* warn only: the FLOP events still run */
  feed(pc, 3, 1.0, 1.0);
  pmu_contention_node_update(pc, &n);
  assert(n.change == PMU_CONTENTION_ENTER && n.seeded);
  assert(n.contended_cpus == 3 && n.gated_cpus == 2 && n.ncpus == 4);
  assert(n.min_ratio > 0.29 && n.min_ratio < 0.31);
  g_now = NS_PER_S;
  feed(pc, 0, 1.0, 1.0);
  feed(pc, 1, 1.0, 1.0);
  feed(pc, 2, 1.0, 1.0);
  pmu_contention_node_update(pc, &n);
  g_now += 61 * NS_PER_S;
  feed(pc, 0, 1.0, 1.0);
  feed(pc, 1, 1.0, 1.0);
  pmu_contention_node_update(pc, &n);
  assert(n.change == PMU_CONTENTION_NONE && n.contended_cpus == 1); /* CPU 2 still in hold */
  feed(pc, 2, 1.0, 1.0);
  pmu_contention_node_update(pc, &n);
  assert(n.change == PMU_CONTENTION_LEAVE && n.contended_cpus == 0 && !n.seeded);
  pmu_contention_free(pc);
}

/* Self-rotation spreads the shares unevenly (Grace full: two events at 66%, six at 77% with solo
 * 0.75): the general-slot ratio is 0.99, so even FLOP events at 0.88 of solo neither warn nor
 * gate. Both ratios low gates. */
static void test_uneven_self_rotation_shares(void)
{
  struct pmu_contention *pc;
  struct pmu_contention_sample s;
  int i;

  fresh();
  pc = make(1, 1, 3, 600.0);
  s.gp_enabled = 8000; /* 6 x 77% + 2 x 66% running of 8 x 1000 ns enabled */
  s.gp_running = 6 * 770 + 2 * 660;
  s.flop_enabled = 2000; /* the two 66% events */
  s.flop_running = 2 * 660;
  s.solo_share = SOLO;
  for (i = 0; i < 20; i++)
    assert(pmu_contention_feed(pc, 0, &s) == 0);
  assert(!pmu_contention_cpu_warned(pc, 0));
  assert(pmu_contention_tick(pc, "test_perf") == PMU_CONTENTION_NONE && g_warns == 0);
  for (i = 0; i < 3; i++)
    feed(pc, 0, 0.3, 0.3);
  assert(pmu_contention_cpu_gated(pc, 0));
  pmu_contention_free(pc);
}

/* Full never gates; reduced with only the general-slot ratio low warns without gating; both low
 * warns and gates. */
static void test_two_machines(void)
{
  struct pmu_contention *pc;
  int i;

  fresh();
  pc = make(1, 0, 2, 600.0);
  for (i = 0; i < 5; i++)
    assert(feed(pc, 0, 0.2, 0.2) == 0);
  assert(pmu_contention_cpu_warned(pc, 0) && !pmu_contention_cpu_gated(pc, 0));
  pmu_contention_free(pc);

  pc = make(1, 1, 2, 600.0);
  for (i = 0; i < 5; i++)
    assert(feed(pc, 0, 0.5, 1.0) == 0);
  assert(pmu_contention_cpu_warned(pc, 0) && !pmu_contention_cpu_gated(pc, 0));
  feed(pc, 0, 0.5, 0.5);
  assert(feed(pc, 0, 0.5, 0.5) == 1);
  assert(pmu_contention_cpu_gated(pc, 0));
  /* The warn state clearing (general slots back) also clears the gate, whatever the FLOP ratio. */
  g_now = NS_PER_S;
  feed(pc, 0, 1.0, 0.5);
  g_now += 601 * NS_PER_S;
  assert(feed(pc, 0, 1.0, 0.5) == 0);
  assert(!pmu_contention_cpu_warned(pc, 0) && !pmu_contention_cpu_gated(pc, 0));
  pmu_contention_free(pc);
}

/* Property: over a long random sequence of ratio pairs, a gate never stands without a warn. */
static void test_gate_never_without_warn(void)
{
  struct pmu_contention *pc;
  unsigned int seed = 12345;
  int i;

  fresh();
  pc = make(1, 1, 3, 30.0);
  for (i = 0; i < 20000; i++) {
    double gp, flop;

    seed = seed * 1103515245U + 12345U;
    gp = (double)((seed >> 16) % 120) / 100.0;
    seed = seed * 1103515245U + 12345U;
    flop = (double)((seed >> 16) % 120) / 100.0;
    g_now += (long long)((seed >> 8) % 40) * NS_PER_S;
    feed(pc, 0, gp, flop);
    assert(!pmu_contention_cpu_gated(pc, 0) || pmu_contention_cpu_warned(pc, 0));
  }
  pmu_contention_free(pc);
}

/* The first measured collect after begin sets the state directly, in every mode: reduced gates
 * and WARNs on that collect; full WARNs without gating; uncontended does neither. */
static void test_begin_seeding(void)
{
  struct pmu_contention *pc;

  fresh();
  pc = make(2, 1, 10, 600.0);
  assert(feed(pc, 0, 0.25, 0.25) == 1);
  assert(feed(pc, 1, 0.25, 0.25) == 1);
  assert(pmu_contention_tick(pc, "test_perf") == PMU_CONTENTION_ENTER);
  assert(g_warns == 1);
  assert(strstr(g_last_warn, "shared on 2 of 2 CPUs (running 25% of solo on the first measured "
                             "collect after begin)") != NULL);
  assert(strstr(g_last_warn, "FLOP keys publish PMU_CONTENDED") != NULL);
  pmu_contention_free(pc);

  fresh();
  pc = make(1, 0, 10, 600.0);
  assert(feed(pc, 0, 0.25, 0.25) == 0);
  assert(pmu_contention_cpu_warned(pc, 0));
  assert(pmu_contention_tick(pc, "test_perf") == PMU_CONTENTION_ENTER && g_warns == 1);
  pmu_contention_free(pc);

  fresh();
  pc = make(1, 1, 10, 600.0);
  assert(feed(pc, 0, 1.0, 1.0) == 0);
  assert(pmu_contention_tick(pc, "test_perf") == PMU_CONTENTION_NONE && g_warns == 0);
  pmu_contention_free(pc);
}

/* Episode with a gate: INFO says the FLOP keys publish again. */
static void test_info_wording_reduced(void)
{
  struct pmu_contention *pc;

  fresh();
  pc = make(1, 1, 1, 60.0);
  collect(pc, 1, 0.2, 0.2);
  collect(pc, 1, 1.0, 1.0);
  g_now = 61 * NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_LEAVE);
  assert(strcmp(g_last_info, "test_perf: PMU counters free again (all CPUs at or above 90% "
                             "of solo for 60 s); FLOP keys publish again\n") == 0);
  pmu_contention_free(pc);
}

/* One WARN and one INFO per hour: a second enter inside the hour is counted, not logged (no
 * holder scan, no INFO for its episode); an enter after the hour WARNs again. */
static void test_hourly_limit(void)
{
  struct pmu_contention *pc;

  fresh();
  pc = make(1, 0, 1, 60.0);
  collect(pc, 1, 0.2, 0.2); /* ENTER: WARN */
  collect(pc, 1, 1.0, 1.0);
  g_now = 61 * NS_PER_S;
  collect(pc, 1, 1.0, 1.0); /* LEAVE: INFO */
  assert(g_warns == 1 && g_infos == 1);
  g_now = 100 * NS_PER_S;
  g_clock_calls = 0;
  assert(collect(pc, 1, 0.2, 0.2) == PMU_CONTENTION_ENTER);
  assert(g_warns == 1 && g_clock_calls == 1); /* the tick's clock only: no holder scan */
  assert(monitor_release_fail_count(MONITOR_REL_FAIL_PMU_CONTENTION) == 1);
  collect(pc, 1, 1.0, 1.0);
  g_now = 200 * NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_LEAVE);
  assert(g_infos == 1); /* the suppressed episode logs no INFO */
  g_now = HOUR_NS + 1;
  assert(collect(pc, 1, 0.2, 0.2) == PMU_CONTENTION_ENTER);
  assert(g_warns == 2);
  assert(monitor_release_fail_count(MONITOR_REL_FAIL_PMU_CONTENTION) == 1);
  pmu_contention_free(pc);
}

/* A SIGHUP re-begin frees and re-makes the per-CPU state, but the limit survives: the seeded
 * enter inside the hour logs nothing, is counted and scans nothing; its leave logs no INFO. */
static void test_limit_survives_rebegin(void)
{
  struct pmu_contention *pc;

  fresh();
  pc = make(1, 1, 3, 60.0);
  collect(pc, 1, 0.2, 0.2); /* seeded ENTER: WARN */
  assert(g_warns == 1);
  pmu_contention_free(pc); /* SIGHUP: cleanup, then begin */
  pc = make(1, 1, 3, 60.0);
  g_now = 300 * NS_PER_S;
  g_clock_calls = 0;
  assert(collect(pc, 1, 0.2, 0.2) == PMU_CONTENTION_ENTER);
  assert(g_warns == 1 && g_clock_calls == 1);
  assert(monitor_release_fail_count(MONITOR_REL_FAIL_PMU_CONTENTION) == 1);
  collect(pc, 1, 1.0, 1.0);
  g_now += 61 * NS_PER_S;
  assert(collect(pc, 1, 1.0, 1.0) == PMU_CONTENTION_LEAVE);
  assert(g_infos == 0);
  g_now = HOUR_NS + 1;
  assert(collect(pc, 1, 0.2, 0.2) == PMU_CONTENTION_NONE); /* window 3: not yet */
  collect(pc, 1, 0.2, 0.2);
  assert(collect(pc, 1, 0.2, 0.2) == PMU_CONTENTION_ENTER && g_warns == 2);
  pmu_contention_free(pc);
}

/* Defaults for out-of-range settings, and NULL / bad input. */
static void test_defaults_and_null(void)
{
  struct pmu_contention_cfg cfg;
  struct pmu_contention *pc;
  struct pmu_contention_node n;
  char note[256];
  struct perf_mux m = {10, 1};
  int i;

  fresh();
  memset(&cfg, 0, sizeof(cfg));
  cfg.window = 5000; /* out of range: default 10 */
  cfg.threshold = 2.0;
  cfg.clock_ns = fake_clock;
  cfg.proc_root = g_proc;
  pc = pmu_contention_new(1, &cfg);
  feed(pc, 0, 1.0, 1.0);
  for (i = 0; i < 9; i++)
    feed(pc, 0, 0.85, 0.85); /* below the default 0.9 */
  assert(!pmu_contention_cpu_warned(pc, 0));
  feed(pc, 0, 0.85, 0.85);
  assert(pmu_contention_cpu_warned(pc, 0));
  pmu_contention_free(pc);
  assert(pmu_contention_new(0, NULL) == NULL);
  pmu_contention_free(NULL);
  pmu_contention_node_update(NULL, &n);
  assert(n.change == PMU_CONTENTION_NONE && n.ncpus == 0);
  assert(pmu_contention_tick(NULL, "x") == PMU_CONTENTION_NONE);
  assert(!pmu_contention_cpu_warned(NULL, 0) && !pmu_contention_cpu_gated(NULL, 0));

  pmu_contention_mode_note(CPU_COUNTER_MODE_REDUCED, CPU_COUNTER_MODE_AUTO, &m, note, sizeof(note));
  assert(strstr(note, "cpu_counter_mode reduced: FLOP keys publish PMU_CONTENDED") == note);
  pmu_contention_mode_note(CPU_COUNTER_MODE_FULL, CPU_COUNTER_MODE_AUTO, &m, note, sizeof(note));
  assert(strcmp(note, "cpu_counter_mode auto is full because perf_event_mux_interval_ms is 10 ms, "
                      "above the kernel default 1 ms; counters left as they are") == 0);
  pmu_contention_mode_note(CPU_COUNTER_MODE_FULL, CPU_COUNTER_MODE_FULL, &m, note, sizeof(note));
  assert(strcmp(note, "cpu_counter_mode full: counters left as they are") == 0);
}

int main(void)
{
  make_proc();
  test_window();
  test_hold();
  test_unmeasured_collects_skipped();
  test_node_counts();
  test_uneven_self_rotation_shares();
  test_two_machines();
  test_gate_never_without_warn();
  test_begin_seeding();
  test_info_wording_reduced();
  test_hourly_limit();
  test_limit_survives_rebegin();
  test_defaults_and_null();
  fake_sysfs_rm(g_proc);
  printf("test_perf_util_contention passed\n");
  return 0;
}

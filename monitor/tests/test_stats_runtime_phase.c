/* stats_runtime_collect_phase_for_tick resets the failed-path list once per window: on each slow
 * tick when the slow tier is on, on a 600 s monotonic stamp when it is off, and never on a forced
 * full collect (write_hdr) or a type reload (SIGHUP). */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "collect.h"
#include "collect_tier.h"
#include "path_open_fail_once.h"
#include "stats.h"
#include "stats_runtime.h"

static int g_resets;
static long long g_mono_us;

void path_open_fail_reset_skips(void)
{
  g_resets++;
}

void cpu_stats_invalidate_file_caches(void) {}
void net_stats_invalidate_iface_cache(void) {}
void auto_disable_optional_stats_by_lspci(void) {}
void metric_profiler_collect_begin(const char *name)
{
  (void)name;
}
void metric_profiler_collect_end(const char *name)
{
  (void)name;
}
void metric_profiler_cycle_begin(void) {}
void metric_profiler_cycle_end(FILE *stream)
{
  (void)stream;
}
void monitor_log_error(const char *fmt, ...)
{
  (void)fmt;
}
void monitor_log_warn(const char *fmt, ...)
{
  (void)fmt;
}
void collect_set_key_active_hook(collect_key_active_fn fn, void *ctx)
{
  (void)fn;
  (void)ctx;
}
int stats_type_init(struct stats_type *type)
{
  (void)type;
  return 0;
}
void stats_type_mark_not_updated(struct stats_type *type)
{
  (void)type;
}
void stats_type_prune_untouched(struct stats_type *type)
{
  (void)type;
}
void stats_type_destroy(struct stats_type *type)
{
  (void)type;
}
struct stats_type *stats_type_for_each(size_t *i)
{
  (void)i;
  return NULL;
}
struct stats_type *stats_type_get(const char *name)
{
  (void)name;
  return NULL;
}

/* Interposes libc: CLOCK_MONOTONIC reads the test's clock, every other clock the kernel's. */
int clock_gettime(clockid_t clk, struct timespec *ts)
{
  if (clk != CLOCK_MONOTONIC)
    return (int)syscall(SYS_clock_gettime, clk, ts);
  ts->tv_sec = (time_t)(g_mono_us / 1000000LL);
  ts->tv_nsec = (long)(g_mono_us % 1000000LL) * 1000L;
  return 0;
}

static void arrange(int tier_enabled)
{
  collect_tier_set_enabled(tier_enabled);
  collect_tier_set_phase(COLLECT_FULL);
  g_mono_us = 1000000LL;
  g_resets = 0;
}

/* sample_freq 30 s, sample_freq_slow 600 s: slow (and the reset) on ticks 0, 20 and 40. */
static void test_reset_only_on_slow_ticks(void)
{
  long long last_slot = -1;
  int tick, full = 0;

  arrange(1);
  for (tick = 0; tick <= 40; tick++) {
    g_mono_us += 30000000LL;
    if (stats_runtime_collect_phase_for_tick(tick * 30.0, &last_slot, 600.0) == COLLECT_FULL)
      full++;
  }
  assert(full == 3);
  assert(g_resets == 3);
}

static void test_no_reset_on_write_hdr_or_reload(void)
{
  long long last_slot = -1;

  arrange(1);
  assert(stats_runtime_collect_phase_for_tick(0.0, &last_slot, 600.0) == COLLECT_FULL);
  assert(g_resets == 1);
  /* write_hdr forces a full collect between slow boundaries. */
  stats_runtime_set_collect_phase(COLLECT_FULL);
  /* SIGHUP: teardown and re-prepare the types. */
  stats_runtime_daemon_reset_types();
  stats_runtime_daemon_prepare_types();
  stats_runtime_daemon_reset_types();
  assert(stats_runtime_collect_phase_for_tick(30.0, &last_slot, 600.0) == COLLECT_FAST_ONLY);
  assert(g_resets == 1);
}

/* Slow tier off: every tick is full, the reset follows the monotonic clock, not now_sec. The
 * first tier-off tick starts the window, so this case runs last. */
static void test_tier_disabled_resets_on_600s_stamp(void)
{
  long long last_slot = 7;
  int i;

  arrange(0);
  assert(stats_runtime_collect_phase_for_tick(0.0, &last_slot, 600.0) == COLLECT_FULL);
  assert(g_resets == 0);
  for (i = 0; i < 19; i++) {
    g_mono_us += 30000000LL;
    /* A wall-clock step (NTP) must not trigger a reset. */
    stats_runtime_collect_phase_for_tick(1e9 * (i % 2), &last_slot, 600.0);
  }
  assert(g_resets == 0);
  g_mono_us += 30000000LL;
  stats_runtime_collect_phase_for_tick(0.0, &last_slot, 600.0);
  assert(g_resets == 1);
  g_mono_us += 599000000LL;
  stats_runtime_collect_phase_for_tick(0.0, &last_slot, 600.0);
  assert(g_resets == 1);
  g_mono_us += 1000000LL;
  stats_runtime_collect_phase_for_tick(0.0, &last_slot, 600.0);
  assert(g_resets == 2);
  assert(last_slot == 7);
}

int main(void)
{
  test_reset_only_on_slow_ticks();
  test_no_reset_on_write_hdr_or_reload();
  test_tier_disabled_resets_on_600s_stamp();
  collect_tier_set_enabled(0);
  printf("test_stats_runtime_phase passed\n");
  return 0;
}

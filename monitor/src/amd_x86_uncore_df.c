/*! \file amd_x86_uncore_df.c
 *  AMD EPYC DRAM traffic via direct perf (x86_uncore_perf.c), one stats type per family: the
 *  amd_df Data Fabric PMU on Rome / Milan, the amd_umc_<N> memory-controller PMUs on Genoa /
 *  Turin (the amd_df Zen4 / Zen5 set when the kernel has no amd_umc PMU). No MSR fallback.
 */

#include <stdio.h>

#include "stats.h"
#include "JOIN.h"
#include "amd_processor.h"
#include "amd_x86_uncore_df.h"
#include "monitor_daemon.h"
#include "monitor_log.h"
#include "x86_uncore_perf.h"

#define KEYS AMD_X86_UNCORE_DF_KEYS

/* Most events one CPU opens on one PMU instance of @p p: a class's events all open on each of its
 * PMUs (amd_df: every channel row; amd_umc_<N>: its own two). */
static int events_per_cpu(const struct x86_uncore_profile *p)
{
  int ci, n = 0;

  for (ci = 0; ci < p->n_classes; ci++)
    if (p->classes[ci].n_events > n)
      n = p->classes[ci].n_events;
  return n;
}

/* Rotation groups of the profile's classes that do not fit n_counters (the largest G), or -1 when
 * one cannot be split. */
static int profile_groups(const struct x86_uncore_profile *p)
{
  int group_of[X86_UNCORE_MAX_CLASS_EVENTS];
  int ci, g = 1;

  for (ci = 0; ci < p->n_classes; ci++) {
    int cg;

    if (p->classes[ci].n_events <= p->n_counters)
      continue;
    cg = x86_uncore_perf_class_groups(&p->classes[ci], p->n_counters, group_of);
    if (cg < 1)
      return -1;
    if (cg > g)
      g = cg;
  }
  return g;
}

/* "<v>" or "unknown" (-1) into @p buf. */
static const char *ms_text(char *buf, size_t cap, long v)
{
  if (v < 0)
    snprintf(buf, cap, "unknown");
  else
    snprintf(buf, cap, "%ld", v);
  return buf;
}

int amd_uncore_fit(struct stats_type *type, struct x86_uncore_perf *u, int cpu_matches,
                   const struct x86_uncore_profile *profile,
                   const struct x86_uncore_profile *fallback)
{
  const enum cpu_counter_mode mode = cpu_counter_mode;
  struct perf_mux m = {-1, -1};
  char pmu_dir[512], mux[96] = "", iv[24], dv[24], verdict[24];
  const struct x86_uncore_class *cls;
  int events, fits, open, groups = 1, fell_back = 0;

  if (type == NULL || u == NULL || profile == NULL)
    return -1;
  u->profile = profile;
  u->rotate = 0;
  u->fit_note[0] = '\0';
  if (!cpu_matches)
    return x86_uncore_perf_begin(type, u, 0);
  if (fallback != NULL && !x86_uncore_perf_present(u, profile)) {
    u->profile = fallback;
    fell_back = 1;
  }
  cls = u->profile->classes;
  events = events_per_cpu(u->profile);
  fits = events <= u->profile->n_counters;
  /* reduced rotates whatever the interval; full and auto open whole at a raised one. */
  if (!fits && mode != CPU_COUNTER_MODE_REDUCED) {
    snprintf(pmu_dir, sizeof(pmu_dir), "%s/amd_df", u->devices_dir);
    m = perf_read_mux(pmu_dir, u->tick_ns);
    if (m.interval_ms < 0 || m.default_ms < 0)
      monitor_log_warn("%s: cannot read %s/perf_event_mux_interval_ms or the timer tick; treated "
                       "as the default\n",
                       type->st_name, pmu_dir);
    snprintf(mux, sizeof(mux), ", amd_df interval %s ms, default %s ms",
             ms_text(iv, sizeof(iv), m.interval_ms), ms_text(dv, sizeof(dv), m.default_ms));
  }
  open = !fits && mode != CPU_COUNTER_MODE_REDUCED &&
         cpu_counter_mode_auto_resolve(m.interval_ms, m.default_ms) == CPU_COUNTER_MODE_FULL;
  u->rotate = !fits && !open && (groups = profile_groups(u->profile)) > 1;
  if (u->rotate)
    snprintf(verdict, sizeof(verdict), "rotated %d", groups);
  else
    snprintf(verdict, sizeof(verdict), "%s", fits ? "fits" : "opened");
  snprintf(u->fit_note, sizeof(u->fit_note), "%s%s %d events per CPU, %d counters%s%s%s: %s%s",
           cls->pmu, cls->indexed ? "<N>" : "", events, u->profile->n_counters,
           fits ? "" : ", mode ", fits ? "" : cpu_counter_mode_name(mode), mux,
           fell_back ? "fallback (no amd_umc PMU), " : "", verdict);
  return x86_uncore_perf_begin(type, u, 1);
}

static struct x86_uncore_perf g_amd_df_rome = X86_UNCORE_PERF_INIT(&x86_uncore_profile_df_zen2);

static int amd_df_rome_begin(struct stats_type *type)
{
  return amd_uncore_fit(type, &g_amd_df_rome, amd_processor_is_rome(processor),
                        &x86_uncore_profile_df_zen2, NULL);
}

static void amd_df_rome_collect(struct stats_type *type)
{
  x86_uncore_perf_collect(type, &g_amd_df_rome);
}

static void amd_df_rome_end(struct stats_type *type)
{
  (void)type;
  x86_uncore_perf_end(&g_amd_df_rome);
}

static struct x86_uncore_perf g_amd_df_milan = X86_UNCORE_PERF_INIT(&x86_uncore_profile_df_zen3);

static int amd_df_milan_begin(struct stats_type *type)
{
  return amd_uncore_fit(type, &g_amd_df_milan, amd_processor_is_milan(processor),
                        &x86_uncore_profile_df_zen3, NULL);
}

static void amd_df_milan_collect(struct stats_type *type)
{
  x86_uncore_perf_collect(type, &g_amd_df_milan);
}

static void amd_df_milan_end(struct stats_type *type)
{
  (void)type;
  x86_uncore_perf_end(&g_amd_df_milan);
}

static struct x86_uncore_perf g_amd_df_genoa = X86_UNCORE_PERF_INIT(&x86_uncore_profile_umc);

static int amd_df_genoa_begin(struct stats_type *type)
{
  return amd_uncore_fit(type, &g_amd_df_genoa, amd_processor_is_genoa(processor),
                        &x86_uncore_profile_umc, &x86_uncore_profile_df_zen5);
}

static void amd_df_genoa_collect(struct stats_type *type)
{
  x86_uncore_perf_collect(type, &g_amd_df_genoa);
}

static void amd_df_genoa_end(struct stats_type *type)
{
  (void)type;
  x86_uncore_perf_end(&g_amd_df_genoa);
}

static struct x86_uncore_perf g_amd_df_turin = X86_UNCORE_PERF_INIT(&x86_uncore_profile_umc);

static int amd_df_turin_begin(struct stats_type *type)
{
  return amd_uncore_fit(type, &g_amd_df_turin, amd_processor_is_turin(processor),
                        &x86_uncore_profile_umc, &x86_uncore_profile_df_zen5);
}

static void amd_df_turin_collect(struct stats_type *type)
{
  x86_uncore_perf_collect(type, &g_amd_df_turin);
}

static void amd_df_turin_end(struct stats_type *type)
{
  (void)type;
  x86_uncore_perf_end(&g_amd_df_turin);
}

struct stats_type amd_x86_uncore_df_rome_stats_type = {
    .st_name = "amd_x86_uncore_df_rome",
    .st_begin = &amd_df_rome_begin,
    .st_collect = &amd_df_rome_collect,
    .st_end = &amd_df_rome_end,
#define X SCHEMA_DEF
    .st_schema_def = JOIN(KEYS),
#undef X
};

struct stats_type amd_x86_uncore_df_milan_stats_type = {
    .st_name = "amd_x86_uncore_df_milan",
    .st_begin = &amd_df_milan_begin,
    .st_collect = &amd_df_milan_collect,
    .st_end = &amd_df_milan_end,
#define X SCHEMA_DEF
    .st_schema_def = JOIN(KEYS),
#undef X
};

struct stats_type amd_x86_uncore_df_genoa_stats_type = {
    .st_name = "amd_x86_uncore_df_genoa",
    .st_begin = &amd_df_genoa_begin,
    .st_collect = &amd_df_genoa_collect,
    .st_end = &amd_df_genoa_end,
#define X SCHEMA_DEF
    .st_schema_def = JOIN(KEYS),
#undef X
};

struct stats_type amd_x86_uncore_df_turin_stats_type = {
    .st_name = "amd_x86_uncore_df_turin",
    .st_begin = &amd_df_turin_begin,
    .st_collect = &amd_df_turin_collect,
    .st_end = &amd_df_turin_end,
#define X SCHEMA_DEF
    .st_schema_def = JOIN(KEYS),
#undef X
};

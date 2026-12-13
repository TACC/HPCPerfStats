/* x86 host_cpu_hw publish: maps x86_core_perf lifetimes (Intel and AMD rows) to schema keys. */
#include <stddef.h>

#include "schema.h"
#include "stats.h"
#include "cpu_counter_metrics_x86_publish.h"

/* Shared W=48 keys carry the software lifetime modulo 2^48 (O11), so the consumer's 48-bit wrap
 * handling stays correct; W=64 keys carry the full lifetime. */
#define X86_W48_MASK ((1ULL << 48) - 1ULL)

struct x86_key_map {
  int event;
  const char *key;
  int intel_only; /* Intel fixed-counter name: NOT_PRESENT on AMD even when the event is open */
};

/* One W=48 row per key; an event may feed several keys. */
static const struct x86_key_map g_x86_keys[] = {
    {X86_CORE_INSTRUCTIONS, "instr_retired_any", 1},
    {X86_CORE_INSTRUCTIONS, "instr_retired", 0},
    {X86_CORE_CYCLES, "cycles_unhalted_core", 1},
    {X86_CORE_CYCLES, "aperf", 0},
    {X86_CORE_REF_CYCLES, "cycles_unhalted_ref", 1},
    {X86_CORE_REF_CYCLES, "mperf", 1},
    {X86_CORE_FP_SCALAR_DOUBLE, "fp_arith_inst_retired_scalar_double", 0},
    {X86_CORE_FP_SCALAR_SINGLE, "fp_arith_inst_retired_scalar_single", 0},
    {X86_CORE_FP_128B_DOUBLE, "fp_arith_inst_retired_128b_packed_double", 0},
    {X86_CORE_FP_128B_SINGLE, "fp_arith_inst_retired_128b_packed_single", 0},
    {X86_CORE_FP_256B_DOUBLE, "fp_arith_inst_retired_256b_packed_double", 0},
    {X86_CORE_FP_256B_SINGLE, "fp_arith_inst_retired_256b_packed_single", 0},
    {X86_CORE_FP_512B_DOUBLE, "fp_arith_inst_retired_512b_packed_double", 0},
    {X86_CORE_FP_512B_SINGLE, "fp_arith_inst_retired_512b_packed_single", 0},
    {X86_CORE_AMD_RET_INSTR, "retired_instructions", 0},
};
#define X86_NKEYS (sizeof(g_x86_keys) / sizeof(g_x86_keys[0]))

/* A composite key: the events it sums and the weight of each. */
struct x86_composite {
  const char *key;
  int (*member)(const struct x86_core_plan *p, int e);
  unsigned int (*weight)(int e);
};

static int flop_total_member(const struct x86_core_plan *p, int e)
{
  return p->flop_total[e];
}

static int dp_member(const struct x86_core_plan *p, int e)
{
  (void)p;
  return e == X86_CORE_AMD_FLOPS_DP_PD || e == X86_CORE_AMD_FLOPS_DP_SD;
}

static unsigned int unit_weight(int e)
{
  (void)e;
  return 1;
}

/* fp_ops_retired: the FLOP-weighted sum over the mode's FLOP-total members (Intel weight = FLOPs
 * per instruction of the umask's width, AMD 0x03 weight 1). amd_fp_dp_ops: Zen5 packed + scalar
 * double. */
static const struct x86_composite g_composites[] = {
    {"fp_ops_retired", flop_total_member, x86_core_event_flop_weight},
    {"amd_fp_dp_ops", dp_member, unit_weight},
};
#define X86_NCOMPOSITES (sizeof(g_composites) / sizeof(g_composites[0]))

/* STATS_SENTINEL_OK when event @p e was read this interval, else why not (an event that is not
 * open and carries no code is NOT_PRESENT). */
static enum stats_sentinel event_code(const struct x86_core_counts *c, int e)
{
  if (c->code[e] != STATS_SENTINEL_OK)
    return (enum stats_sentinel)c->code[e];
  return c->have[e] ? STATS_SENTINEL_OK : STATS_SENTINEL_NOT_PRESENT;
}

/* Value when @p code is OK, else the code; NOT_PRESENT is left to the caller's
 * stats_set_missing_all. */
static void publish_value(struct stats *stats, const char *key, enum stats_sentinel code,
                          unsigned long long val)
{
  if (code == STATS_SENTINEL_OK)
    stats_set(stats, key, val);
  else if (code != STATS_SENTINEL_NOT_PRESENT)
    stats_set_missing(stats, key, code);
}

/* 1 when the members of @p k sit in more than one rotation group (always on counts as one). */
static int composite_split(const struct x86_core_plan *p, const struct x86_composite *k)
{
  int e, first = -1;

  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    if (!k->member(p, e))
      continue;
    if (first < 0)
      first = e;
    else if (p->group[e] != p->group[first])
      return 1;
  }
  return 0;
}

/* Weighted sum of @p k's member lifetimes, or the merged code of its members (any failure, then
 * PMU_CONTENDED, then ROTATED_OUT; never a partial sum). Members split across groups count a
 * rotated-out member that measured since begin as measured: the key then carries the sum of the
 * last measured lifetimes. NOT_PRESENT without a member. */
static void publish_composite(struct stats *stats, const struct x86_core_counts *c,
                              const struct x86_composite *k)
{
  enum stats_sentinel code = STATS_SENTINEL_OK;
  unsigned long long sum = 0;
  int split = composite_split(&c->plan, k);
  int e, any = 0;

  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    enum stats_sentinel s;

    if (!k->member(&c->plan, e))
      continue;
    any = 1;
    s = event_code(c, e);
    if (split && s == STATS_SENTINEL_ROTATED_OUT && c->measured[e])
      s = STATS_SENTINEL_OK;
    code = stats_sentinel_merge(code, s);
    sum += k->weight(e) * c->life[e];
  }
  publish_value(stats, k->key, any ? code : STATS_SENTINEL_NOT_PRESENT, sum);
}

void publish_x86_measured_stats(struct stats *stats, const struct x86_core_counts *c, int is_amd)
{
  size_t k;

  if (stats == NULL || c == NULL)
    return;
  for (k = 0; k < X86_NKEYS; k++) {
    const struct x86_key_map *m = &g_x86_keys[k];

    if (is_amd && m->intel_only)
      continue;
    publish_value(stats, m->key, event_code(c, m->event), c->life[m->event] & X86_W48_MASK);
  }
  for (k = 0; k < X86_NCOMPOSITES; k++)
    publish_composite(stats, c, &g_composites[k]);
  /* D6 PMU sharing: W=64 ns lifetimes summed over the CPU's open events; no solo key without a
   * known counter count. */
  if (c->have_times) {
    stats_set(stats, "pmu_enabled_time", c->pmu_enabled_ns);
    stats_set(stats, "pmu_running_time", c->pmu_running_ns);
    if (c->have_solo)
      stats_set(stats, "pmu_solo_running_time", c->pmu_solo_ns);
  }
}

/* 1 when a member of @p k is in a rotation group under @p p. */
static int composite_rotated(const struct x86_core_plan *p, const struct x86_composite *k)
{
  int e;

  for (e = 0; e < X86_CORE_NEVENTS; e++)
    if (k->member(p, e) && p->group[e] >= 0)
      return 1;
  return 0;
}

void publish_x86_rotation_groups(struct schema *sc, const struct x86_core_plan *plan, int is_amd)
{
  unsigned int g;
  size_t k;

  if (sc == NULL || plan == NULL)
    return;
  g = plan->groups > 1 ? (unsigned int)plan->groups : 0U;
  /* A key the schema lacks returns -1: nothing to mark. */
  for (k = 0; k < X86_NKEYS; k++) {
    const struct x86_key_map *m = &g_x86_keys[k];
    int rotated = !(is_amd && m->intel_only) && plan->group[m->event] >= 0;

    (void)schema_set_rotation_groups(sc, m->key, rotated ? g : 0U);
  }
  for (k = 0; k < X86_NCOMPOSITES; k++)
    (void)schema_set_rotation_groups(sc, g_composites[k].key,
                                     composite_rotated(plan, &g_composites[k]) ? g : 0U);
}

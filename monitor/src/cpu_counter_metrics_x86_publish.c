/* x86 host_cpu_hw publish: maps x86_core_perf lifetimes (Intel and AMD rows) to schema keys. */
#include <stddef.h>

#include "stats.h"
#include "cpu_counter_metrics_x86_publish.h"

/* Shared W=48 keys carry the software lifetime modulo 2^48 (O11), so the consumer's 48-bit wrap
 * handling stays correct; W=64 keys carry the full lifetime. */
#define X86_W48_MASK ((1ULL << 48) - 1ULL)

struct x86_key_map {
  int event;
  const char *key;
  int intel_only; /* Intel fixed-counter name: NOT_PRESENT on AMD even when the event is open */
  int full_only;  /* per-width key: DISABLED in fit, even when its event is open there */
};

/* One W=48 row per key; an event may feed several keys. */
static const struct x86_key_map g_x86_keys[] = {
    {X86_CORE_INSTRUCTIONS, "instr_retired_any", 1, 0},
    {X86_CORE_INSTRUCTIONS, "instr_retired", 0, 0},
    {X86_CORE_CYCLES, "cycles_unhalted_core", 1, 0},
    {X86_CORE_CYCLES, "aperf", 0, 0},
    {X86_CORE_REF_CYCLES, "cycles_unhalted_ref", 1, 0},
    {X86_CORE_REF_CYCLES, "mperf", 1, 0},
    {X86_CORE_FP_SCALAR_DOUBLE, "fp_arith_inst_retired_scalar_double", 0, 1},
    {X86_CORE_FP_SCALAR_SINGLE, "fp_arith_inst_retired_scalar_single", 0, 1},
    {X86_CORE_FP_128B_DOUBLE, "fp_arith_inst_retired_128b_packed_double", 0, 1},
    {X86_CORE_FP_128B_SINGLE, "fp_arith_inst_retired_128b_packed_single", 0, 1},
    {X86_CORE_FP_256B_DOUBLE, "fp_arith_inst_retired_256b_packed_double", 0, 1},
    {X86_CORE_FP_256B_SINGLE, "fp_arith_inst_retired_256b_packed_single", 0, 1},
    {X86_CORE_FP_512B_DOUBLE, "fp_arith_inst_retired_512b_packed_double", 0, 1},
    {X86_CORE_FP_512B_SINGLE, "fp_arith_inst_retired_512b_packed_single", 0, 1},
    {X86_CORE_AMD_RET_INSTR, "retired_instructions", 0, 0},
};
#define X86_NKEYS (sizeof(g_x86_keys) / sizeof(g_x86_keys[0]))

/* FLOPs per count of each event that feeds fp_ops_retired: Intel FP_ARITH counts an FMA twice
 * and a packed op once per lane; AMD event 0x03 already counts FLOPs. 0 = not a FLOP event. */
static const unsigned char g_flop_weight[X86_CORE_NEVENTS] = {
    [X86_CORE_FP_SCALAR_DOUBLE] = 1, [X86_CORE_FP_SCALAR_SINGLE] = 1, [X86_CORE_FP_128B_DOUBLE] = 2,
    [X86_CORE_FP_128B_SINGLE] = 4,   [X86_CORE_FP_256B_DOUBLE] = 4,   [X86_CORE_FP_256B_SINGLE] = 8,
    [X86_CORE_FP_512B_DOUBLE] = 8,   [X86_CORE_FP_512B_SINGLE] = 16,  [X86_CORE_FP_1_FLOP] = 1,
    [X86_CORE_FP_4_FLOPS] = 4,       [X86_CORE_FP_8_FLOPS] = 8,       [X86_CORE_AMD_FLOPS] = 1,
};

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

/* fp_ops_retired: the FLOP-weighted sum over the selected events, or the first selected event's
 * code when any did not measure (never a partial sum). NOT_PRESENT without a selected one. */
static void publish_fp_ops_retired(struct stats *stats, const struct x86_core_counts *c)
{
  enum stats_sentinel code = STATS_SENTINEL_NOT_PRESENT;
  unsigned long long sum = 0;
  int e;

  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    if (g_flop_weight[e] == 0 || !c->selected[e])
      continue;
    code = event_code(c, e);
    if (code != STATS_SENTINEL_OK)
      break;
    sum += g_flop_weight[e] * c->life[e];
  }
  publish_value(stats, "fp_ops_retired", code, sum);
}

void publish_x86_measured_stats(struct stats *stats, const struct x86_core_counts *c, int is_amd)
{
  enum stats_sentinel pd, sd;
  size_t k;

  if (stats == NULL || c == NULL)
    return;
  for (k = 0; k < X86_NKEYS; k++) {
    const struct x86_key_map *m = &g_x86_keys[k];

    if (is_amd && m->intel_only)
      continue;
    publish_value(stats, m->key,
                  (m->full_only && c->mode != CPU_COUNTER_MODE_FULL && c->selected[m->event])
                      ? STATS_SENTINEL_DISABLED
                      : event_code(c, m->event),
                  c->life[m->event] & X86_W48_MASK);
  }
  publish_fp_ops_retired(stats, c);
  /* Zen5 double-precision FLOPs = packed + scalar, only when both measured this interval. */
  pd = event_code(c, X86_CORE_AMD_FLOPS_DP_PD);
  sd = event_code(c, X86_CORE_AMD_FLOPS_DP_SD);
  publish_value(stats, "amd_fp_dp_ops", pd != STATS_SENTINEL_OK ? pd : sd,
                c->life[X86_CORE_AMD_FLOPS_DP_PD] + c->life[X86_CORE_AMD_FLOPS_DP_SD]);
  /* D6 PMU sharing: W=64 ns lifetimes summed over the CPU's open events; no solo key without a
   * known counter count. */
  if (c->have_times) {
    stats_set(stats, "pmu_enabled_time", c->pmu_enabled_ns);
    stats_set(stats, "pmu_running_time", c->pmu_running_ns);
    if (c->have_solo)
      stats_set(stats, "pmu_solo_running_time", c->pmu_solo_ns);
  }
}

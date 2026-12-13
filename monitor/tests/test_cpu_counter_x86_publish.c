/* x86 host_cpu_hw publish (publish_x86_measured_stats, publish_x86_rotation_groups): event -> key
 * mapping for the Intel and AMD rows (Intel fixed-counter names never on AMD), W=48 keys modulo
 * 2^48 (O11), W=64 FLOP and D6 sharing keys at full width, fp_ops_retired as the FLOP-weighted
 * sum over the mode's FLOP-total members only, the per-width keys in every mode, composite codes
 * merged by stats_sentinel_merge (failure > PMU_CONTENDED > ROTATED_OUT > OK), split composites as
 * the sum of the members' last measured lifetimes, NOT_PRESENT keys left to the caller, and
 * schema option G on the keys that can rotate out. Each named case prints one "PASS <case>". */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "cpu_counter_metrics_x86_publish.h"
#include "schema.h"
#include "stats.h"
#include "test_stats_missing_stub.h"
#include "test_stats_stub.h"

#define W48 (1ULL << 48)

struct event_key {
  int event;
  const char *key;
};

static const struct event_key g_w48_keys[] = {
    {X86_CORE_INSTRUCTIONS, "instr_retired_any"},
    {X86_CORE_INSTRUCTIONS, "instr_retired"},
    {X86_CORE_CYCLES, "cycles_unhalted_core"},
    {X86_CORE_CYCLES, "aperf"},
    {X86_CORE_REF_CYCLES, "cycles_unhalted_ref"},
    {X86_CORE_REF_CYCLES, "mperf"},
    {X86_CORE_FP_SCALAR_DOUBLE, "fp_arith_inst_retired_scalar_double"},
    {X86_CORE_FP_SCALAR_SINGLE, "fp_arith_inst_retired_scalar_single"},
    {X86_CORE_FP_128B_DOUBLE, "fp_arith_inst_retired_128b_packed_double"},
    {X86_CORE_FP_128B_SINGLE, "fp_arith_inst_retired_128b_packed_single"},
    {X86_CORE_FP_256B_DOUBLE, "fp_arith_inst_retired_256b_packed_double"},
    {X86_CORE_FP_256B_SINGLE, "fp_arith_inst_retired_256b_packed_single"},
    {X86_CORE_FP_512B_DOUBLE, "fp_arith_inst_retired_512b_packed_double"},
    {X86_CORE_FP_512B_SINGLE, "fp_arith_inst_retired_512b_packed_single"},
    {X86_CORE_AMD_RET_INSTR, "retired_instructions"},
};
#define N_W48 (sizeof(g_w48_keys) / sizeof(g_w48_keys[0]))

/* Retired with the catalog-only events: never published by any class or mode. */
static const char *const g_retired_keys[] = {"mem_load_uops_retired_l1_hit",
                                             "mem_load_uops_retired_l2_hit",
                                             "mem_load_uops_retired_llc_hit",
                                             "l1d_replacement",
                                             "retired_branch_instr",
                                             "retired_misp_branch_instr",
                                             "ls_dispatch"};
#define N_RETIRED (sizeof(g_retired_keys) / sizeof(g_retired_keys[0]))

/* Intel-only events: never open on an AMD row. */
static const int g_intel_only[] = {
    X86_CORE_REF_CYCLES,     X86_CORE_FP_SCALAR_DOUBLE, X86_CORE_FP_SCALAR_SINGLE,
    X86_CORE_FP_128B_DOUBLE, X86_CORE_FP_128B_SINGLE,   X86_CORE_FP_256B_DOUBLE,
    X86_CORE_FP_256B_SINGLE, X86_CORE_FP_512B_DOUBLE,   X86_CORE_FP_512B_SINGLE,
    X86_CORE_FP_1_FLOP,      X86_CORE_FP_4_FLOPS,       X86_CORE_FP_8_FLOPS,
};
#define N_INTEL_ONLY (sizeof(g_intel_only) / sizeof(g_intel_only[0]))

/* FLOPs per count of each event that feeds fp_ops_retired (an FMA counts twice in the Intel
 * events, AMD 0x03 counts FLOPs); events not listed weigh 0. */
static const struct {
  int event;
  unsigned long long weight;
} g_weights[] = {
    {X86_CORE_FP_SCALAR_DOUBLE, 1}, {X86_CORE_FP_SCALAR_SINGLE, 1}, {X86_CORE_FP_128B_DOUBLE, 2},
    {X86_CORE_FP_128B_SINGLE, 4},   {X86_CORE_FP_256B_DOUBLE, 4},   {X86_CORE_FP_256B_SINGLE, 8},
    {X86_CORE_FP_512B_DOUBLE, 8},   {X86_CORE_FP_512B_SINGLE, 16},  {X86_CORE_FP_1_FLOP, 1},
    {X86_CORE_FP_4_FLOPS, 4},       {X86_CORE_FP_8_FLOPS, 8},       {X86_CORE_AMD_FLOPS, 1},
};
#define N_WEIGHTS (sizeof(g_weights) / sizeof(g_weights[0]))

/* Intel reduced FLOP-total members: 0x04, 0x80 and the combined 0x03, 0x18, 0x60. */
static const int g_intel_reduced_total[] = {X86_CORE_FP_1_FLOP, X86_CORE_FP_128B_DOUBLE,
                                            X86_CORE_FP_4_FLOPS, X86_CORE_FP_8_FLOPS,
                                            X86_CORE_FP_512B_SINGLE};
#define N_REDUCED_TOTAL (sizeof(g_intel_reduced_total) / sizeof(g_intel_reduced_total[0]))

/* Intel fixed-counter key names: never published on AMD, even with the generic event open. */
static const char *const g_intel_fixed_keys[] = {"instr_retired_any", "cycles_unhalted_core",
                                                 "cycles_unhalted_ref", "mperf"};
#define N_INTEL_FIXED (sizeof(g_intel_fixed_keys) / sizeof(g_intel_fixed_keys[0]))

static struct stats g_dummy_stats;

void stats_set(struct stats *stats, const char *key, unsigned long long val)
{
  test_stats_set_stub(stats, key, val);
}

/* Recording schema setter: the last G set per key (0 = cleared). */
#define MAX_G_KEYS 64
static char g_g_keys[MAX_G_KEYS][48];
static unsigned int g_g_vals[MAX_G_KEYS];
static int g_n_g;

int schema_set_rotation_groups(struct schema *sc, const char *key, unsigned int g)
{
  int i;

  assert(sc != NULL && key != NULL);
  for (i = 0; i < g_n_g; i++)
    if (strcmp(g_g_keys[i], key) == 0)
      break;
  if (i == g_n_g) {
    assert(g_n_g < MAX_G_KEYS);
    snprintf(g_g_keys[g_n_g++], sizeof(g_g_keys[0]), "%s", key);
  }
  g_g_vals[i] = g > 1 ? g : 0;
  return 0;
}

/* Last G recorded for @p key; -1 when the key was never set. */
static int g_of(const char *key)
{
  int i;

  for (i = 0; i < g_n_g; i++)
    if (strcmp(g_g_keys[i], key) == 0)
      return (int)g_g_vals[i];
  return -1;
}

static void publish(const struct x86_core_counts *c, int is_amd, struct test_stats_stub *stub)
{
  test_stats_stub_reset(stub);
  test_stats_stub_bind(stub);
  test_stats_missing_reset();
  publish_x86_measured_stats(&g_dummy_stats, c, is_amd);
  test_stats_stub_unbind();
}

static int has_key(const struct test_stats_stub *stub, const char *key)
{
  unsigned long long val;

  return test_stats_stub_find(stub, key, &val);
}

static unsigned long long value(const struct test_stats_stub *stub, const char *key)
{
  unsigned long long val = 0;

  assert(test_stats_stub_find(stub, key, &val));
  return val;
}

/* Expected fp_ops_retired: weight x lifetime summed over the FLOP-total members. */
static unsigned long long weighted_total(const struct x86_core_counts *c)
{
  unsigned long long sum = 0;
  size_t k;

  for (k = 0; k < N_WEIGHTS; k++) {
    if (c->plan.flop_total[g_weights[k].event])
      sum += g_weights[k].weight * c->life[g_weights[k].event];
  }
  return sum;
}

/* Every event open, measured and always on; every weighted event a FLOP-total member; event e's
 * lifetime is 2^48 + 100 + e so masking and mapping both show. */
static void all_open(struct x86_core_counts *c)
{
  size_t k;
  int e;

  memset(c, 0, sizeof(*c));
  c->plan.groups = 1;
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    c->have[e] = 1;
    c->measured[e] = 1;
    c->plan.group[e] = PERF_ROTATE_ALWAYS_ON;
    c->life[e] = W48 + 100ULL + (unsigned long long)e;
  }
  for (k = 0; k < N_WEIGHTS; k++)
    c->plan.flop_total[g_weights[k].event] = 1;
}

/* Intel reduced as the reader reports it: every Intel event open (the per-width ones feed their
 * keys), the five reduced umasks the FLOP-total members, nothing rotating. */
static void intel_reduced(struct x86_core_counts *c)
{
  size_t k;
  int e;

  all_open(c);
  memset(c->plan.flop_total, 0, sizeof(c->plan.flop_total));
  for (e = X86_CORE_AMD_RET_INSTR; e < X86_CORE_NEVENTS; e++) {
    c->have[e] = 0;
    c->code[e] = STATS_SENTINEL_NOT_PRESENT;
    c->plan.group[e] = X86_CORE_NOT_OPEN;
  }
  for (k = 0; k < N_REDUCED_TOTAL; k++)
    c->plan.flop_total[g_intel_reduced_total[k]] = 1;
}

/* Intel full: the 8 per-width events the members, the combined umasks not open. */
static void intel_full(struct x86_core_counts *c)
{
  int e;

  intel_reduced(c);
  memset(c->plan.flop_total, 0, sizeof(c->plan.flop_total));
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++)
    c->plan.flop_total[e] = 1;
  for (e = X86_CORE_FP_1_FLOP; e <= X86_CORE_FP_8_FLOPS; e++) {
    c->have[e] = 0;
    c->code[e] = STATS_SENTINEL_NOT_PRESENT;
    c->plan.group[e] = X86_CORE_NOT_OPEN;
  }
}

static void test_mapping_and_widths(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  all_open(&c);
  publish(&c, 0, &stub);
  /* W=48 keys carry the lifetime modulo 2^48. */
  for (k = 0; k < N_W48; k++)
    assert(value(&stub, g_w48_keys[k].key) == 100ULL + (unsigned long long)g_w48_keys[k].event);
  /* W=64 FLOP keys carry the full value; amd_fp_dp_ops = packed + scalar double. */
  assert(value(&stub, "fp_ops_retired") == weighted_total(&c));
  assert(value(&stub, "amd_fp_dp_ops") ==
         2ULL * W48 + 200ULL + X86_CORE_AMD_FLOPS_DP_PD + X86_CORE_AMD_FLOPS_DP_SD);
  assert(test_stats_missing_count() == 0);
  /* x86 never publishes util, Grace, DRAM channel or retired keys: the caller marks them. */
  assert(!has_key(&stub, "cpu_util_total_accum_us"));
  assert(!has_key(&stub, "cpu_clock_est_cycles"));
  assert(!has_key(&stub, "arm_est_flops"));
  assert(!has_key(&stub, "dram_chan0_bytes"));
  for (k = 0; k < N_RETIRED; k++)
    assert(!has_key(&stub, g_retired_keys[k]) && test_stats_missing_code(g_retired_keys[k]) == 0);
  c.life[X86_CORE_INSTRUCTIONS] = 12345ULL;
  publish(&c, 0, &stub);
  assert(value(&stub, "instr_retired") == 12345ULL);
  assert(value(&stub, "instr_retired_any") == 12345ULL);
}

/* Intel reduced: fp_ops_retired sums the five reduced members only; the per-width events that
 * also open in reduced (each feeds its key) never add, so 0x04 / 0x80 count once and the six
 * other widths, whose FLOPs the combined umasks already hold, never. */
static void test_fp_ops_retired_reduced_no_double_count(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  intel_reduced(&c);
  c.life[X86_CORE_FP_1_FLOP] = 1ULL;
  c.life[X86_CORE_FP_128B_DOUBLE] = 10ULL;
  c.life[X86_CORE_FP_4_FLOPS] = 100ULL;
  c.life[X86_CORE_FP_8_FLOPS] = 1000ULL;
  c.life[X86_CORE_FP_512B_SINGLE] = 10000ULL;
  c.life[X86_CORE_FP_SCALAR_DOUBLE] = 777ULL; /* open, publishing its key, not a member */
  c.life[X86_CORE_FP_256B_SINGLE] = 555ULL;
  c.life[X86_CORE_AMD_FLOPS] = 999ULL;
  publish(&c, 0, &stub);
  assert(value(&stub, "fp_ops_retired") == 1ULL + 20ULL + 400ULL + 8000ULL + 160000ULL);
  assert(value(&stub, "fp_arith_inst_retired_scalar_double") == 777ULL);
  /* A non-member's failure never reaches fp_ops_retired. */
  c.code[X86_CORE_FP_SCALAR_DOUBLE] = STATS_SENTINEL_READ_FAILED;
  c.code[X86_CORE_FP_256B_SINGLE] = STATS_SENTINEL_ROTATED_OUT;
  publish(&c, 0, &stub);
  assert(value(&stub, "fp_ops_retired") == 168421ULL);
  /* AMD Zen3 / Zen4: the 0x03 event alone, 1 FLOP per count. */
  memset(&c, 0, sizeof(c));
  c.plan.groups = 1;
  c.have[X86_CORE_AMD_FLOPS] = c.plan.flop_total[X86_CORE_AMD_FLOPS] = 1;
  c.plan.group[X86_CORE_AMD_FLOPS] = PERF_ROTATE_ALWAYS_ON;
  c.life[X86_CORE_AMD_FLOPS] = W48 + 5ULL;
  publish(&c, 1, &stub);
  assert(value(&stub, "fp_ops_retired") == W48 + 5ULL);
  /* No member (no class row): nothing set, NOT_PRESENT via the caller. */
  memset(&c, 0, sizeof(c));
  c.have[X86_CORE_INSTRUCTIONS] = 1;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired") && test_stats_missing_code("fp_ops_retired") == 0);
  printf("PASS fp_ops_retired_reduced_no_double_count\n");
}

/* Intel full: the 8 per-width members at 1 / 1 / 2 / 4 / 4 / 8 / 8 / 16 FLOPs per count; the
 * combined umasks are not open and add nothing. */
static void test_fp_ops_retired_full_per_width(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  int e;

  intel_full(&c);
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++)
    c.life[e] = 10ULL;
  c.life[X86_CORE_FP_4_FLOPS] = 999ULL;
  publish(&c, 0, &stub);
  assert(value(&stub, "fp_ops_retired") == 10ULL * (1 + 1 + 2 + 4 + 4 + 8 + 8 + 16));
  assert(value(&stub, "fp_arith_inst_retired_512b_packed_single") == 10ULL);
  assert(test_stats_missing_count() == 0);
  printf("PASS fp_ops_retired_full_per_width\n");
}

/* The publisher's weights are the reader's FLOP definition (x86_core_event_flop_weight). */
static void test_flop_weights_match_table(void)
{
  size_t k;
  int e, n = 0;

  for (k = 0; k < N_WEIGHTS; k++)
    assert(x86_core_event_flop_weight(g_weights[k].event) == g_weights[k].weight);
  for (e = 0; e < X86_CORE_NEVENTS; e++)
    n += x86_core_event_flop_weight(e) != 0;
  assert((size_t)n == N_WEIGHTS);
  assert(x86_core_event_flop_weight(-1) == 0 && x86_core_event_flop_weight(X86_CORE_NEVENTS) == 0);
}

/* Members split across rotation groups (Intel HT on: the reduced members in groups 0..2): before
 * every member measured once, fp_ops_retired is ROTATED_OUT; after, every collect publishes the
 * sum of the members' last measured lifetimes, monotone across the cycle. A member in one group
 * with the others always on is split too. */
static void test_split_composite_sum_last_measured_monotone(void)
{
  static const signed char groups[N_REDUCED_TOTAL] = {0, 0, 1, 1, 2};
  struct test_stats_stub stub;
  struct x86_core_counts c;
  unsigned long long last = 0;
  size_t k;
  int t;

  intel_reduced(&c);
  c.plan.groups = 3;
  for (k = 0; k < N_REDUCED_TOTAL; k++) {
    c.plan.group[g_intel_reduced_total[k]] = groups[k];
    c.life[g_intel_reduced_total[k]] = 0;
    c.measured[g_intel_reduced_total[k]] = 0;
  }
  for (t = 0; t < 7; t++) {
    int active = t % 3;
    unsigned long long want = 0;
    int all_measured = 1;

    for (k = 0; k < N_REDUCED_TOTAL; k++) {
      int e = g_intel_reduced_total[k];

      if (groups[k] == active) {
        c.code[e] = STATS_SENTINEL_OK;
        c.life[e] += 30ULL; /* the group's wall-scaled delta */
        c.measured[e] = 1;
      } else {
        c.code[e] = STATS_SENTINEL_ROTATED_OUT;
      }
      all_measured &= c.measured[e];
      want += x86_core_event_flop_weight(e) * c.life[e];
    }
    publish(&c, 0, &stub);
    if (!all_measured) {
      assert(!has_key(&stub, "fp_ops_retired"));
      assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_ROTATED_OUT);
      continue;
    }
    assert(value(&stub, "fp_ops_retired") == want && want >= last);
    last = want;
  }
  assert(last == 30ULL * (3 * 1 + 3 * 2 + 2 * 4 + 2 * 8 + 2 * 16)); /* group 0 counted 3 times */
  /* Zen5 watchdog on: PD and SD in different groups; amd_fp_dp_ops the same way. */
  all_open(&c);
  c.plan.groups = 2;
  c.plan.group[X86_CORE_AMD_FLOPS_DP_PD] = 0;
  c.plan.group[X86_CORE_AMD_FLOPS_DP_SD] = 1;
  c.code[X86_CORE_AMD_FLOPS_DP_SD] = STATS_SENTINEL_ROTATED_OUT;
  publish(&c, 1, &stub);
  assert(value(&stub, "amd_fp_dp_ops") ==
         c.life[X86_CORE_AMD_FLOPS_DP_PD] + c.life[X86_CORE_AMD_FLOPS_DP_SD]);
  c.measured[X86_CORE_AMD_FLOPS_DP_SD] = 0;
  publish(&c, 1, &stub);
  assert(test_stats_missing_code("amd_fp_dp_ops") == STATS_SENTINEL_ROTATED_OUT);
  printf("PASS split_composite_sum_last_measured_monotone\n");
}

/* Composite codes: any failure > PMU_CONTENDED > ROTATED_OUT > OK, in either member order; a
 * composite whose members share one group publishes ROTATED_OUT while it is rotated out (no
 * stale sum), and a gated (PMU_CONTENDED) member is never hidden behind ROTATED_OUT. */
static void test_rotated_out_merge_rank(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  /* Every member in group 1 (co-grouped), rotated out: ROTATED_OUT, not a value. */
  intel_reduced(&c);
  c.plan.groups = 2;
  for (k = 0; k < N_REDUCED_TOTAL; k++) {
    c.plan.group[g_intel_reduced_total[k]] = 1;
    c.code[g_intel_reduced_total[k]] = STATS_SENTINEL_ROTATED_OUT;
  }
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_ROTATED_OUT);
  /* -13 over -14, in either order. */
  c.code[X86_CORE_FP_1_FLOP] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_CONTENDED);
  c.code[X86_CORE_FP_1_FLOP] = STATS_SENTINEL_ROTATED_OUT;
  c.code[X86_CORE_FP_512B_SINGLE] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_CONTENDED);
  /* A failure over -13 and -14. */
  c.code[X86_CORE_FP_8_FLOPS] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  c.code[X86_CORE_FP_1_FLOP] = STATS_SENTINEL_READ_FAILED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_READ_FAILED);
  /* Split members: a gated member wins over the measured, rotated-out ones. */
  intel_reduced(&c);
  c.plan.groups = 2;
  c.plan.group[X86_CORE_FP_1_FLOP] = 1;
  c.code[X86_CORE_FP_1_FLOP] = STATS_SENTINEL_ROTATED_OUT;
  c.code[X86_CORE_FP_4_FLOPS] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_CONTENDED);
  /* -14 over OK on a plain key: amd_fp_dp_ops co-grouped and rotated out. */
  all_open(&c);
  c.plan.groups = 2;
  c.plan.group[X86_CORE_AMD_FLOPS_DP_PD] = c.plan.group[X86_CORE_AMD_FLOPS_DP_SD] = 0;
  c.code[X86_CORE_AMD_FLOPS_DP_PD] = c.code[X86_CORE_AMD_FLOPS_DP_SD] = STATS_SENTINEL_ROTATED_OUT;
  publish(&c, 1, &stub);
  assert(test_stats_missing_code("amd_fp_dp_ops") == STATS_SENTINEL_ROTATED_OUT);
  c.code[X86_CORE_AMD_FLOPS_DP_SD] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 1, &stub);
  assert(test_stats_missing_code("amd_fp_dp_ops") == STATS_SENTINEL_NOT_SCHEDULED);
  printf("PASS rotated_out_merge_rank\n");
}

/* The eight per-width keys publish their event's value in reduced and full alike, or
 * ROTATED_OUT while their group is not counting; never DISABLED. */
static void test_per_width_keys_publish_every_mode(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;
  int mode;

  for (mode = 0; mode < 2; mode++) {
    if (mode == 0)
      intel_reduced(&c);
    else
      intel_full(&c);
    publish(&c, 0, &stub);
    for (k = 0; k < N_W48; k++) {
      int e = g_w48_keys[k].event;

      if (e < X86_CORE_FP_SCALAR_DOUBLE || e > X86_CORE_FP_512B_SINGLE)
        continue;
      assert(value(&stub, g_w48_keys[k].key) == 100ULL + (unsigned long long)e);
    }
    assert(test_stats_missing_count() == 0);
    c.code[X86_CORE_FP_256B_DOUBLE] = STATS_SENTINEL_ROTATED_OUT;
    publish(&c, 0, &stub);
    assert(test_stats_missing_code("fp_arith_inst_retired_256b_packed_double") ==
           STATS_SENTINEL_ROTATED_OUT);
    assert(!has_key(&stub, "fp_arith_inst_retired_256b_packed_double"));
  }
  printf("PASS per_width_keys_publish_every_mode\n");
}

/* A contention-gated CPU in reduced: fp_ops_retired publishes PMU_CONTENDED (never a sum), any
 * other failure of a member wins over it; instructions keep publishing. */
static void test_contended_flop_events_precedence(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  intel_reduced(&c);
  for (k = 0; k < N_REDUCED_TOTAL; k++)
    c.code[g_intel_reduced_total[k]] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_CONTENDED);
  assert(has_key(&stub, "instr_retired"));
  assert(test_stats_missing_code("fp_arith_inst_retired_512b_packed_single") ==
         STATS_SENTINEL_PMU_CONTENDED);
  c.code[X86_CORE_FP_8_FLOPS] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  intel_reduced(&c);
  c.code[X86_CORE_FP_4_FLOPS] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_CONTENDED);
}

/* Any member that did not measure: its code, never a partial sum; two failures: the first in
 * event order. An unopened member (EINVAL: NOT_PRESENT) leaves the key to the caller. */
static void test_weighted_total_first_sentinel(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  intel_reduced(&c);
  c.code[X86_CORE_FP_8_FLOPS] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  c.code[X86_CORE_FP_128B_DOUBLE] = STATS_SENTINEL_READ_FAILED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_READ_FAILED);
  intel_reduced(&c);
  c.have[X86_CORE_FP_4_FLOPS] = 0;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == 0);
  c.code[X86_CORE_FP_4_FLOPS] = STATS_SENTINEL_PMU_BUSY;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_BUSY);
}

static void test_unmeasured_event_publishes_its_code(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  all_open(&c);
  c.code[X86_CORE_INSTRUCTIONS] = STATS_SENTINEL_NOT_SCHEDULED;
  c.code[X86_CORE_FP_128B_SINGLE] = STATS_SENTINEL_READ_FAILED;
  c.code[X86_CORE_FP_512B_DOUBLE] = STATS_SENTINEL_COUNTER_RESET;
  c.have[X86_CORE_AMD_RET_INSTR] = 0;
  c.code[X86_CORE_AMD_RET_INSTR] = STATS_SENTINEL_PERMISSION_DENIED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "instr_retired") && !has_key(&stub, "instr_retired_any"));
  assert(test_stats_missing_code("instr_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  assert(test_stats_missing_code("instr_retired_any") == STATS_SENTINEL_NOT_SCHEDULED);
  assert(test_stats_missing_code("fp_arith_inst_retired_128b_packed_single") ==
         STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("fp_arith_inst_retired_512b_packed_double") ==
         STATS_SENTINEL_COUNTER_RESET);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("retired_instructions") == STATS_SENTINEL_PERMISSION_DENIED);
  assert(value(&stub, "aperf") == 100ULL + X86_CORE_CYCLES);
  assert(test_stats_missing_count() == 6);
  /* A stale lifetime of a closed event never leaks out. */
  all_open(&c);
  c.have[X86_CORE_FP_256B_SINGLE] = 0;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_arith_inst_retired_256b_packed_single"));
  assert(test_stats_missing_code("fp_arith_inst_retired_256b_packed_single") == 0);
}

static void test_dp_sum_needs_both_events(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  all_open(&c);
  c.code[X86_CORE_AMD_FLOPS_DP_SD] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "amd_fp_dp_ops"));
  assert(test_stats_missing_code("amd_fp_dp_ops") == STATS_SENTINEL_NOT_SCHEDULED);
  c.code[X86_CORE_AMD_FLOPS_DP_PD] = STATS_SENTINEL_READ_FAILED; /* first failure wins */
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("amd_fp_dp_ops") == STATS_SENTINEL_READ_FAILED);
  all_open(&c);
  c.have[X86_CORE_AMD_FLOPS_DP_SD] = 0;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "amd_fp_dp_ops") && test_stats_missing_code("amd_fp_dp_ops") == 0);
}

static void test_amd_row_leaves_intel_keys_to_caller(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  /* Zen4 shape: generic instructions / cycles, retired instructions and total FLOPs. */
  all_open(&c);
  for (k = 0; k < N_INTEL_ONLY; k++)
    c.have[g_intel_only[k]] = c.plan.flop_total[g_intel_only[k]] = 0;
  c.have[X86_CORE_AMD_FLOPS_DP_PD] = c.have[X86_CORE_AMD_FLOPS_DP_SD] = 0;
  publish(&c, 1, &stub);
  for (k = 0; k < N_W48; k++) {
    size_t j;
    int intel_only = 0;

    for (j = 0; j < N_INTEL_ONLY; j++)
      intel_only |= g_w48_keys[k].event == g_intel_only[j];
    for (j = 0; j < N_INTEL_FIXED; j++)
      intel_only |= strcmp(g_w48_keys[k].key, g_intel_fixed_keys[j]) == 0;
    assert(has_key(&stub, g_w48_keys[k].key) == !intel_only);
  }
  assert(value(&stub, "fp_ops_retired") == W48 + 100ULL + X86_CORE_AMD_FLOPS);
  assert(!has_key(&stub, "mperf") && !has_key(&stub, "amd_fp_dp_ops"));
  assert(test_stats_missing_count() == 0);
}

static void test_fixed_counter_names_by_vendor(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  all_open(&c);
  publish(&c, 1, &stub);
  assert(value(&stub, "instr_retired") == 100ULL + X86_CORE_INSTRUCTIONS);
  for (k = 0; k < N_INTEL_FIXED; k++)
    assert(!has_key(&stub, g_intel_fixed_keys[k]));
  c.code[X86_CORE_INSTRUCTIONS] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 1, &stub);
  assert(test_stats_missing_code("instr_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  assert(test_stats_missing_code("instr_retired_any") == 0);
  c.code[X86_CORE_INSTRUCTIONS] = STATS_SENTINEL_OK;
  publish(&c, 0, &stub);
  assert(value(&stub, "instr_retired_any") == 100ULL + X86_CORE_INSTRUCTIONS);
  assert(value(&stub, "cycles_unhalted_core") == 100ULL + X86_CORE_CYCLES);
  assert(value(&stub, "cycles_unhalted_ref") == 100ULL + X86_CORE_REF_CYCLES);
  assert(value(&stub, "mperf") == 100ULL + X86_CORE_REF_CYCLES);
}

static void test_nothing_open_sets_nothing(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  memset(&c, 0, sizeof(c));
  c.life[X86_CORE_CYCLES] = 999ULL;
  publish(&c, 0, &stub);
  assert(stub.n == 0 && test_stats_missing_count() == 0);
}

static void test_sharing_keys(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  memset(&c, 0, sizeof(c));
  c.have_times = 1;
  c.have_solo = 1;
  c.pmu_enabled_ns = W48 + 9000ULL;
  c.pmu_running_ns = W48 + 2500ULL;
  c.pmu_solo_ns = 7000ULL;
  publish(&c, 0, &stub);
  assert(value(&stub, "pmu_enabled_time") == W48 + 9000ULL);
  assert(value(&stub, "pmu_running_time") == W48 + 2500ULL);
  assert(value(&stub, "pmu_solo_running_time") == 7000ULL);
  c.have_solo = 0;
  publish(&c, 0, &stub);
  assert(has_key(&stub, "pmu_running_time") && !has_key(&stub, "pmu_solo_running_time"));
  c.have_times = 0;
  c.have_solo = 1;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "pmu_enabled_time") && !has_key(&stub, "pmu_solo_running_time"));
  assert(test_stats_missing_count() == 0);
}

/* Schema option G: every key whose event rotates and every composite with a rotated member get
 * G; always-on keys, pmu_* and (on AMD) the Intel fixed names are cleared; G 1 clears all. */
static void test_schema_groups_on_rotated_keys(void)
{
  struct schema sc;
  struct x86_core_plan p;
  int e;

  memset(&sc, 0, sizeof(sc));
  memset(&p, 0, sizeof(p));
  /* Intel reduced, watchdog on: the six other widths rotate in 3 groups. */
  p.groups = 3;
  for (e = 0; e < X86_CORE_NEVENTS; e++)
    p.group[e] = e <= X86_CORE_FP_8_FLOPS ? PERF_ROTATE_ALWAYS_ON : X86_CORE_NOT_OPEN;
  p.group[X86_CORE_FP_SCALAR_DOUBLE] = 0;
  p.group[X86_CORE_FP_256B_DOUBLE] = 1;
  p.flop_total[X86_CORE_FP_1_FLOP] = 1;
  g_n_g = 0;
  publish_x86_rotation_groups(&sc, &p, 0);
  assert(g_of("fp_arith_inst_retired_scalar_double") == 3);
  assert(g_of("fp_arith_inst_retired_256b_packed_double") == 3);
  assert(g_of("fp_arith_inst_retired_512b_packed_single") == 0);
  assert(g_of("instr_retired") == 0 && g_of("fp_ops_retired") == 0);
  assert(g_of("amd_fp_dp_ops") == 0 && g_of("pmu_running_time") == -1);
  /* A member in a group: fp_ops_retired gets G. */
  p.group[X86_CORE_FP_1_FLOP] = 2;
  publish_x86_rotation_groups(&sc, &p, 0);
  assert(g_of("fp_ops_retired") == 3);
  /* Zen5: instructions rotate; on AMD the Intel fixed names stay clear. */
  memset(&p, 0, sizeof(p));
  p.groups = 2;
  memset(p.group, X86_CORE_NOT_OPEN, sizeof(p.group));
  p.group[X86_CORE_INSTRUCTIONS] = p.group[X86_CORE_AMD_RET_INSTR] = 1;
  p.group[X86_CORE_AMD_FLOPS_DP_PD] = 0;
  p.group[X86_CORE_AMD_FLOPS] = PERF_ROTATE_ALWAYS_ON;
  p.flop_total[X86_CORE_AMD_FLOPS] = 1;
  publish_x86_rotation_groups(&sc, &p, 1);
  assert(g_of("instr_retired") == 2 && g_of("retired_instructions") == 2);
  assert(g_of("instr_retired_any") == 0 && g_of("amd_fp_dp_ops") == 2);
  assert(g_of("fp_ops_retired") == 0);
  /* Nothing rotates: every key cleared; NULL arguments are ignored. */
  p.groups = 1;
  publish_x86_rotation_groups(&sc, &p, 1);
  assert(g_of("instr_retired") == 0 && g_of("amd_fp_dp_ops") == 0);
  publish_x86_rotation_groups(NULL, &p, 0);
  publish_x86_rotation_groups(&sc, NULL, 0);
}

static void test_null_inputs_ignored(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  all_open(&c);
  test_stats_stub_reset(&stub);
  test_stats_stub_bind(&stub);
  test_stats_missing_reset();
  publish_x86_measured_stats(NULL, &c, 0);
  publish_x86_measured_stats(&g_dummy_stats, NULL, 1);
  test_stats_stub_unbind();
  assert(stub.n == 0 && test_stats_missing_count() == 0);
}

int main(void)
{
  test_mapping_and_widths();
  test_fp_ops_retired_reduced_no_double_count();
  test_fp_ops_retired_full_per_width();
  test_flop_weights_match_table();
  test_split_composite_sum_last_measured_monotone();
  test_rotated_out_merge_rank();
  test_per_width_keys_publish_every_mode();
  test_contended_flop_events_precedence();
  test_weighted_total_first_sentinel();
  test_unmeasured_event_publishes_its_code();
  test_dp_sum_needs_both_events();
  test_amd_row_leaves_intel_keys_to_caller();
  test_fixed_counter_names_by_vendor();
  test_nothing_open_sets_nothing();
  test_sharing_keys();
  test_schema_groups_on_rotated_keys();
  test_null_inputs_ignored();
  printf("test_cpu_counter_x86_publish passed\n");
  return 0;
}

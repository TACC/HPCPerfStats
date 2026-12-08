/* x86 host_cpu_hw publish (publish_x86_measured_stats): event -> key mapping for the Intel and
 * AMD rows (Intel fixed-counter names never on AMD), W=48 keys modulo 2^48 (O11), W=64 FLOP and
 * D6 sharing keys at full width, fp_ops_retired as the FLOP-weighted sum over the selected
 * events, keys the counter mode leaves out DISABLED, each unmeasured event's code instead of a
 * value, and NOT_PRESENT keys left to the caller. */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "cpu_counter_metrics_x86_publish.h"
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

/* Intel reduced row: the 3 fixed events and the five umasks that fit 8 counters. */
static const int g_intel_reduced[] = {
    X86_CORE_INSTRUCTIONS,   X86_CORE_CYCLES,     X86_CORE_REF_CYCLES, X86_CORE_FP_1_FLOP,
    X86_CORE_FP_128B_DOUBLE, X86_CORE_FP_4_FLOPS, X86_CORE_FP_8_FLOPS, X86_CORE_FP_512B_SINGLE};
#define N_INTEL_REDUCED (sizeof(g_intel_reduced) / sizeof(g_intel_reduced[0]))

/* Intel fixed-counter key names: never published on AMD, even with the generic event open. */
static const char *const g_intel_fixed_keys[] = {"instr_retired_any", "cycles_unhalted_core",
                                                 "cycles_unhalted_ref", "mperf"};
#define N_INTEL_FIXED (sizeof(g_intel_fixed_keys) / sizeof(g_intel_fixed_keys[0]))

static struct stats g_dummy_stats;

void stats_set(struct stats *stats, const char *key, unsigned long long val)
{
  test_stats_set_stub(stats, key, val);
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

/* Expected fp_ops_retired: weight x lifetime summed over the selected events. */
static unsigned long long weighted_total(const struct x86_core_counts *c)
{
  unsigned long long sum = 0;
  size_t k;

  for (k = 0; k < N_WEIGHTS; k++) {
    if (c->selected[g_weights[k].event])
      sum += g_weights[k].weight * c->life[g_weights[k].event];
  }
  return sum;
}

/* Every event open and selected in full mode; event e's lifetime is 2^48 + 100 + e so masking
 * and mapping both show. */
static void all_open(struct x86_core_counts *c)
{
  int e;

  memset(c, 0, sizeof(*c));
  c->mode = CPU_COUNTER_MODE_FULL;
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    c->have[e] = 1;
    c->selected[e] = 1;
    c->life[e] = W48 + 100ULL + (unsigned long long)e;
  }
}

/* Intel reduced as the reader reports it: the reduced row open, the six other widths DISABLED. */
static void intel_reduced(struct x86_core_counts *c)
{
  size_t k;
  int e;

  all_open(c);
  c->mode = CPU_COUNTER_MODE_REDUCED;
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    c->have[e] = 0;
    c->selected[e] = 0;
    c->code[e] = STATS_SENTINEL_NOT_PRESENT;
  }
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_8_FLOPS; e++)
    c->code[e] = STATS_SENTINEL_DISABLED;
  for (k = 0; k < N_INTEL_REDUCED; k++) {
    c->have[g_intel_reduced[k]] = 1;
    c->selected[g_intel_reduced[k]] = 1;
    c->code[g_intel_reduced[k]] = STATS_SENTINEL_OK;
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

  /* Below 2^48 the W=48 value is the lifetime itself. */
  c.life[X86_CORE_INSTRUCTIONS] = 12345ULL;
  publish(&c, 0, &stub);
  assert(value(&stub, "instr_retired") == 12345ULL);
  assert(value(&stub, "instr_retired_any") == 12345ULL);
}

/* fp_ops_retired = sum of weight x lifetime over the events the mode selected. */
static void test_weighted_fp_ops_retired(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  int e;

  /* Intel full: the 8 per-width events, 1 / 1 / 2 / 4 / 4 / 8 / 8 / 16 FLOPs per count. */
  memset(&c, 0, sizeof(c));
  c.mode = CPU_COUNTER_MODE_FULL;
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++) {
    c.have[e] = c.selected[e] = 1;
    c.life[e] = 10ULL;
  }
  publish(&c, 0, &stub);
  assert(value(&stub, "fp_ops_retired") == 10ULL * (1 + 1 + 2 + 4 + 4 + 8 + 8 + 16));
  assert(value(&stub, "fp_arith_inst_retired_512b_packed_single") == 10ULL);
  assert(test_stats_missing_count() == 0);

  /* Intel reduced: 0x03 x 1 + 0x04 x 2 + 0x18 x 4 + 0x60 x 8 + 0x80 x 16. */
  intel_reduced(&c);
  c.life[X86_CORE_FP_1_FLOP] = 1ULL;
  c.life[X86_CORE_FP_128B_DOUBLE] = 10ULL;
  c.life[X86_CORE_FP_4_FLOPS] = 100ULL;
  c.life[X86_CORE_FP_8_FLOPS] = 1000ULL;
  c.life[X86_CORE_FP_512B_SINGLE] = 10000ULL;
  publish(&c, 0, &stub);
  assert(value(&stub, "fp_ops_retired") == 1ULL + 20ULL + 400ULL + 8000ULL + 160000ULL);

  /* Unselected events never add, whatever their lifetime or code. */
  c.life[X86_CORE_FP_SCALAR_DOUBLE] = 777ULL;
  c.have[X86_CORE_FP_SCALAR_DOUBLE] = 1;
  c.code[X86_CORE_FP_SCALAR_DOUBLE] = STATS_SENTINEL_READ_FAILED;
  c.life[X86_CORE_AMD_FLOPS] = 999ULL;
  publish(&c, 0, &stub);
  assert(value(&stub, "fp_ops_retired") == 168421ULL);

  /* AMD Zen3 / Zen4: the 0x03 event alone, 1 FLOP per count. */
  memset(&c, 0, sizeof(c));
  c.mode = CPU_COUNTER_MODE_REDUCED;
  c.have[X86_CORE_AMD_FLOPS] = c.selected[X86_CORE_AMD_FLOPS] = 1;
  c.life[X86_CORE_AMD_FLOPS] = W48 + 5ULL;
  publish(&c, 1, &stub);
  assert(value(&stub, "fp_ops_retired") == W48 + 5ULL);

  /* No selected FLOP event (no class row): nothing set, NOT_PRESENT via the caller. */
  memset(&c, 0, sizeof(c));
  c.have[X86_CORE_INSTRUCTIONS] = c.selected[X86_CORE_INSTRUCTIONS] = 1;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired") && test_stats_missing_code("fp_ops_retired") == 0);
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

/* A contention-gated CPU in reduced: fp_ops_retired publishes PMU_CONTENDED (never a sum), any
 * other failure of a FLOP event wins over it in either order, and the per-width keys stay
 * DISABLED; instructions keep publishing. */
static void test_contended_flop_events_precedence(void)
{
  static const int flop[] = {X86_CORE_FP_1_FLOP, X86_CORE_FP_128B_DOUBLE, X86_CORE_FP_4_FLOPS,
                             X86_CORE_FP_8_FLOPS, X86_CORE_FP_512B_SINGLE};
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  intel_reduced(&c);
  for (k = 0; k < sizeof(flop) / sizeof(flop[0]); k++)
    c.code[flop[k]] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_CONTENDED);
  assert(has_key(&stub, "instr_retired"));
  assert(test_stats_missing_code("fp_arith_inst_retired_512b_packed_single") ==
         STATS_SENTINEL_DISABLED);
  /* First FLOP event contended, a later one not scheduled: NOT_SCHEDULED. */
  c.code[X86_CORE_FP_8_FLOPS] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  /* First FLOP event failed, the later ones contended: the failure. */
  intel_reduced(&c);
  c.code[X86_CORE_FP_1_FLOP] = STATS_SENTINEL_READ_FAILED;
  c.code[X86_CORE_FP_8_FLOPS] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_READ_FAILED);
  /* One event contended, the rest OK: still no partial sum. */
  intel_reduced(&c);
  c.code[X86_CORE_FP_4_FLOPS] = STATS_SENTINEL_PMU_CONTENDED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_CONTENDED);
}

/* Any selected weighted event that did not measure: its code, never a partial sum. */
static void test_weighted_total_first_sentinel(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  intel_reduced(&c);
  c.code[X86_CORE_FP_8_FLOPS] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  /* Two bad events: the first in event order wins. */
  c.code[X86_CORE_FP_128B_DOUBLE] = STATS_SENTINEL_READ_FAILED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_READ_FAILED);

  /* A combined umask the kernel rejected (EINVAL -> NOT_PRESENT, not open): no partial sum,
   * the key is left to the caller's NOT_PRESENT. */
  intel_reduced(&c);
  c.have[X86_CORE_FP_4_FLOPS] = 0;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_code("fp_ops_retired") == 0);
  /* Open failure with an errno code (EBUSY): that code. */
  c.code[X86_CORE_FP_4_FLOPS] = STATS_SENTINEL_PMU_BUSY;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_PMU_BUSY);
}

/* Intel reduced: all 8 per-width keys are DISABLED, the two whose events are open included. */
static void test_reduced_disables_per_width_keys(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  intel_reduced(&c);
  publish(&c, 0, &stub);
  for (k = 0; k < N_W48; k++) {
    if (g_w48_keys[k].event < X86_CORE_FP_SCALAR_DOUBLE ||
        g_w48_keys[k].event > X86_CORE_FP_512B_SINGLE)
      continue;
    assert(!has_key(&stub, g_w48_keys[k].key));
    assert(test_stats_missing_code(g_w48_keys[k].key) == STATS_SENTINEL_DISABLED);
  }
  assert(value(&stub, "instr_retired") == 100ULL + X86_CORE_INSTRUCTIONS);
  assert(has_key(&stub, "fp_ops_retired"));
  assert(test_stats_missing_count() == 8);
  /* A per-width event that failed to open in reduced is still DISABLED (configuration wins). */
  c.have[X86_CORE_FP_512B_SINGLE] = 0;
  c.code[X86_CORE_FP_512B_SINGLE] = STATS_SENTINEL_PMU_BUSY;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("fp_arith_inst_retired_512b_packed_single") ==
         STATS_SENTINEL_DISABLED);

  /* Zen5 reduced: the DP pair is DISABLED, so amd_fp_dp_ops is DISABLED. */
  memset(&c, 0, sizeof(c));
  c.mode = CPU_COUNTER_MODE_REDUCED;
  c.have[X86_CORE_AMD_FLOPS] = c.selected[X86_CORE_AMD_FLOPS] = 1;
  c.code[X86_CORE_AMD_FLOPS_DP_PD] = STATS_SENTINEL_DISABLED;
  c.code[X86_CORE_AMD_FLOPS_DP_SD] = STATS_SENTINEL_DISABLED;
  publish(&c, 1, &stub);
  assert(test_stats_missing_code("amd_fp_dp_ops") == STATS_SENTINEL_DISABLED);
  assert(has_key(&stub, "fp_ops_retired"));
}

static void test_unmeasured_event_publishes_its_code(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;

  all_open(&c);
  c.code[X86_CORE_INSTRUCTIONS] = STATS_SENTINEL_NOT_SCHEDULED;
  c.code[X86_CORE_FP_128B_SINGLE] = STATS_SENTINEL_READ_FAILED;
  c.code[X86_CORE_FP_512B_DOUBLE] = STATS_SENTINEL_COUNTER_RESET;
  /* Open failure: the event is not open but keeps its errno code. */
  c.have[X86_CORE_AMD_RET_INSTR] = 0;
  c.code[X86_CORE_AMD_RET_INSTR] = STATS_SENTINEL_PERMISSION_DENIED;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "instr_retired"));
  assert(!has_key(&stub, "instr_retired_any"));
  assert(test_stats_missing_code("instr_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  assert(test_stats_missing_code("instr_retired_any") == STATS_SENTINEL_NOT_SCHEDULED);
  assert(test_stats_missing_code("fp_arith_inst_retired_128b_packed_single") ==
         STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("fp_arith_inst_retired_512b_packed_double") ==
         STATS_SENTINEL_COUNTER_RESET);
  assert(test_stats_missing_code("fp_ops_retired") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("retired_instructions") == STATS_SENTINEL_PERMISSION_DENIED);
  assert(!has_key(&stub, "retired_instructions"));
  /* Other events of the same CPU still publish. */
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

  /* Both unmeasured: the packed event's code comes first. */
  c.code[X86_CORE_AMD_FLOPS_DP_PD] = STATS_SENTINEL_READ_FAILED;
  publish(&c, 0, &stub);
  assert(test_stats_missing_code("amd_fp_dp_ops") == STATS_SENTINEL_READ_FAILED);

  /* Packed open, scalar not present (no row): no partial sum, left to the caller. */
  all_open(&c);
  c.have[X86_CORE_AMD_FLOPS_DP_SD] = 0;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "amd_fp_dp_ops"));
  assert(test_stats_missing_code("amd_fp_dp_ops") == 0);
}

static void test_amd_row_leaves_intel_keys_to_caller(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  /* Zen4 shape: generic instructions / cycles, retired instructions and total FLOPs. */
  all_open(&c);
  for (k = 0; k < N_INTEL_ONLY; k++)
    c.have[g_intel_only[k]] = c.selected[g_intel_only[k]] = 0;
  c.have[X86_CORE_AMD_FLOPS_DP_PD] = c.selected[X86_CORE_AMD_FLOPS_DP_PD] = 0;
  c.have[X86_CORE_AMD_FLOPS_DP_SD] = c.selected[X86_CORE_AMD_FLOPS_DP_SD] = 0;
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
  assert(value(&stub, "retired_instructions") == 100ULL + X86_CORE_AMD_RET_INSTR);
  assert(value(&stub, "instr_retired") == 100ULL + X86_CORE_INSTRUCTIONS);
  assert(value(&stub, "aperf") == 100ULL + X86_CORE_CYCLES);
  assert(value(&stub, "fp_ops_retired") == W48 + 100ULL + X86_CORE_AMD_FLOPS);
  assert(!has_key(&stub, "mperf"));
  assert(!has_key(&stub, "amd_fp_dp_ops"));
  /* Nothing marked here: the caller's stats_set_missing_all(NOT_PRESENT) covers them. */
  assert(test_stats_missing_count() == 0);
}

static void test_fixed_counter_names_by_vendor(void)
{
  struct test_stats_stub stub;
  struct x86_core_counts c;
  size_t k;

  /* Same counts, generic instructions / cycles / ref-cycles all open. */
  all_open(&c);
  publish(&c, 1, &stub);
  assert(value(&stub, "instr_retired") == 100ULL + X86_CORE_INSTRUCTIONS);
  assert(value(&stub, "aperf") == 100ULL + X86_CORE_CYCLES);
  for (k = 0; k < N_INTEL_FIXED; k++)
    assert(!has_key(&stub, g_intel_fixed_keys[k]));
  assert(test_stats_missing_count() == 0);

  /* An unmeasured instructions event on AMD still marks only instr_retired. */
  c.code[X86_CORE_INSTRUCTIONS] = STATS_SENTINEL_NOT_SCHEDULED;
  publish(&c, 1, &stub);
  assert(test_stats_missing_code("instr_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  assert(test_stats_missing_code("instr_retired_any") == 0);
  c.code[X86_CORE_INSTRUCTIONS] = STATS_SENTINEL_OK;

  publish(&c, 0, &stub);
  assert(value(&stub, "instr_retired_any") == 100ULL + X86_CORE_INSTRUCTIONS);
  assert(value(&stub, "instr_retired") == 100ULL + X86_CORE_INSTRUCTIONS);
  assert(value(&stub, "cycles_unhalted_core") == 100ULL + X86_CORE_CYCLES);
  assert(value(&stub, "aperf") == 100ULL + X86_CORE_CYCLES);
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
  assert(stub.n == 0);
  assert(test_stats_missing_count() == 0);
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

  /* Unknown counter count: no guessed solo baseline. */
  c.have_solo = 0;
  publish(&c, 0, &stub);
  assert(has_key(&stub, "pmu_running_time"));
  assert(!has_key(&stub, "pmu_solo_running_time"));

  /* No open event: no sharing keys, NOT_PRESENT via the caller. */
  c.have_times = 0;
  c.have_solo = 1;
  publish(&c, 0, &stub);
  assert(!has_key(&stub, "pmu_enabled_time"));
  assert(!has_key(&stub, "pmu_running_time"));
  assert(!has_key(&stub, "pmu_solo_running_time"));
  assert(test_stats_missing_count() == 0);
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
  assert(stub.n == 0);
  assert(test_stats_missing_count() == 0);
}

int main(void)
{
  test_mapping_and_widths();
  test_weighted_fp_ops_retired();
  test_weighted_total_first_sentinel();
  test_flop_weights_match_table();
  test_contended_flop_events_precedence();
  test_reduced_disables_per_width_keys();
  test_unmeasured_event_publishes_its_code();
  test_dp_sum_needs_both_events();
  test_amd_row_leaves_intel_keys_to_caller();
  test_fixed_counter_names_by_vendor();
  test_nothing_open_sets_nothing();
  test_sharing_keys();
  test_null_inputs_ignored();
  printf("test_cpu_counter_x86_publish passed\n");
  return 0;
}

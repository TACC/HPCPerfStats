/* `arm` host_cpu_hw accumulate/publish math: util, fail-soft cycles, and the measured
 * arm_core_perf keys.
 *
 * O15 (3.1): the removed aarch64 overlay must never revive the /proc/stat synthetic
 * instr / FLOP / FP estimate; those keys come only from measured counters.
 * O16: measured CYC > 0 overwrites aperf / mperf / cpu_clock_est_cycles, else fail-soft stays. */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "cpu_counter_metrics_arm_publish.h"
#include "cpu_counter_metrics_arm_state.h"
#include "stats.h"
#include "test_stats_missing_stub.h"
#include "test_stats_stub.h"

#define W48 (1ULL << 48)

int nr_cpus = 2;

static unsigned long long s_ctr0[2];
static unsigned long long s_ctr1[2];
static unsigned long long s_ctr2[2];
static unsigned long long s_ctr3[2];
static unsigned long long s_ctr4[2];
static unsigned long long s_ctr5[2];
static unsigned long long s_aperf[2];
static unsigned long long s_mperf[2];
static unsigned long long s_arm_dram[2];

unsigned long long *g_arm_ctr0 = s_ctr0;
unsigned long long *g_arm_ctr1 = s_ctr1;
unsigned long long *g_arm_ctr2 = s_ctr2;
unsigned long long *g_arm_ctr3 = s_ctr3;
unsigned long long *g_arm_ctr4 = s_ctr4;
unsigned long long *g_arm_ctr5 = s_ctr5;
unsigned long long *g_arm_aperf = s_aperf;
unsigned long long *g_arm_mperf = s_mperf;
unsigned long long *g_arm_dram_bytes = s_arm_dram;

static const char *const g_measured_only_keys[] = {"instr_retired",
                                                   "arm_est_flops",
                                                   "arm_fp_dp_spec",
                                                   "arm_fp_sp_spec",
                                                   "arm_fp_hp_spec",
                                                   "arm_int8_ops",
                                                   "arm_int16_ops",
                                                   "fp_arith_inst_retired_scalar_double",
                                                   "fp_arith_inst_retired_128b_packed_double",
                                                   "fp_arith_inst_retired_256b_packed_double",
                                                   "fp_arith_inst_retired_512b_packed_double",
                                                   "fp_arith_inst_retired_scalar_single",
                                                   "fp_arith_inst_retired_128b_packed_single",
                                                   "fp_arith_inst_retired_256b_packed_single",
                                                   "fp_arith_inst_retired_512b_packed_single",
                                                   NULL};

void stats_set(struct stats *stats, const char *key, unsigned long long val)
{
  test_stats_set_stub(stats, key, val);
}

/* schema_set_rotation_groups recorder: the last G set per key. */
#define ROT_SET_MAX 16
static struct {
  char key[64];
  unsigned int g;
} g_rot_set[ROT_SET_MAX];
static int g_rot_n;

int schema_set_rotation_groups(struct schema *sc, const char *key, unsigned int g)
{
  int i;

  assert(sc != NULL && key != NULL);
  for (i = 0; i < g_rot_n && strcmp(g_rot_set[i].key, key) != 0; i++)
    ;
  if (i == g_rot_n) {
    assert(g_rot_n < ROT_SET_MAX);
    snprintf(g_rot_set[g_rot_n++].key, sizeof(g_rot_set[0].key), "%s", key);
  }
  g_rot_set[i].g = g;
  return 0;
}

/* The G last set on @p key, or -1 when never set. */
static int rot_g(const char *key)
{
  int i;

  for (i = 0; i < g_rot_n; i++)
    if (strcmp(g_rot_set[i].key, key) == 0)
      return (int)g_rot_set[i].g;
  return -1;
}

static struct stats g_dummy_stats;

static void reset_arm_arrays(void)
{
  memset(s_ctr0, 0, sizeof(s_ctr0));
  memset(s_ctr1, 0, sizeof(s_ctr1));
  memset(s_ctr2, 0, sizeof(s_ctr2));
  memset(s_ctr3, 0, sizeof(s_ctr3));
  memset(s_ctr4, 0, sizeof(s_ctr4));
  memset(s_ctr5, 0, sizeof(s_ctr5));
  memset(s_aperf, 0, sizeof(s_aperf));
  memset(s_mperf, 0, sizeof(s_mperf));
  memset(s_arm_dram, 0, sizeof(s_arm_dram));
}

static void busy_sample(struct arm_cpu_sample *sample)
{
  memset(sample, 0, sizeof(*sample));
  sample->util_total = 50.0;
  sample->util_user = 30.0;
  sample->util_sys = 10.0;
  sample->util_irq = 5.0;
  sample->util_nice = 5.0;
  sample->clock_khz = 2000000.0;
}

static void test_accumulate_from_util_sample(void)
{
  struct arm_cpu_sample sample;

  busy_sample(&sample);
  reset_arm_arrays();
  arm_accumulate_from_util_sample(0, &sample, 1000000LL);
  /* *_accum_us are CPU microseconds (util% / 100 x wall us). c122-018 regression: percent x us
   * was published, 100x the /proc/stat user time of the loaded CPUs. */
  assert(s_ctr0[0] == 500000ULL);
  assert(s_ctr1[0] == 300000ULL);
  assert(s_ctr2[0] == 100000ULL);
  assert(s_ctr3[0] == 50000ULL);
  assert(s_ctr4[0] == 50000ULL);
  /* Fail-soft cycles: act = ctr5 / aperf, ref = mperf; DRAM estimate 16 B per active cycle. */
  assert(s_ctr5[0] == 1000000000ULL);
  assert(s_mperf[0] == 2000000000ULL);
  assert(s_aperf[0] == 1000000000ULL);
  assert(s_arm_dram[0] == 16000000000ULL);

  arm_accumulate_from_util_sample(0, &sample, 0);
  assert(s_ctr0[0] == 500000ULL);
  arm_accumulate_from_util_sample(0, NULL, 1000000LL);
  assert(s_ctr0[0] == 500000ULL);

  /* Idle util=0: ctr5/aperf flat; mperf still advances (ref). */
  reset_arm_arrays();
  memset(&sample, 0, sizeof(sample));
  sample.clock_khz = 2000000.0;
  arm_accumulate_from_util_sample(0, &sample, 1000000LL);
  assert(s_ctr0[0] == 0ULL);
  assert(s_ctr5[0] == 0ULL);
  assert(s_aperf[0] == 0ULL);
  assert(s_mperf[0] == 2000000000ULL);

  /* Util must accumulate even when clock_khz is missing. */
  reset_arm_arrays();
  busy_sample(&sample);
  sample.clock_khz = 0.0;
  arm_accumulate_from_util_sample(0, &sample, 1000000LL);
  assert(s_ctr0[0] == 500000ULL);
  assert(s_ctr1[0] == 300000ULL);
  assert(s_ctr5[0] == 0ULL);
  assert(s_arm_dram[0] == 0ULL);
  assert(s_mperf[0] == 0ULL);
}

static void test_publish_never_synthesizes_instr_or_flops(void)
{
  struct test_stats_stub stub;
  struct arm_cpu_sample sample;
  unsigned long long val;
  int k;

  reset_arm_arrays();
  busy_sample(&sample);
  arm_accumulate_from_util_sample(0, &sample, 1000000LL);
  test_stats_stub_reset(&stub);
  test_stats_stub_bind(&stub);
  test_stats_missing_reset();
  publish_arm_cpu_stats(&g_dummy_stats, 0);
  /* No per-channel DRAM reader on Grace: NOT_BUILT, never a hard 0. */
  assert(!test_stats_stub_find(&stub, "dram_chan0_bytes", &val));
  assert(test_stats_missing_code("dram_chan0_bytes") == STATS_SENTINEL_NOT_BUILT);
  assert(test_stats_missing_code("dram_chan3_bytes") == STATS_SENTINEL_NOT_BUILT);
  /* O15: a busy CPU with no measured counters emits no instr / FLOP / FP value at all. */
  for (k = 0; g_measured_only_keys[k] != NULL; k++)
    assert(!test_stats_stub_find(&stub, g_measured_only_keys[k], &val));
  assert(test_stats_stub_find(&stub, "cpu_util_total_accum_us", &val) && val == 500000ULL);
  assert(test_stats_stub_find(&stub, "cpu_clock_est_cycles", &val) && val == 1000000000ULL);
  assert(test_stats_stub_find(&stub, "aperf", &val) && val == 1000000000ULL);
  assert(test_stats_stub_find(&stub, "mperf", &val) && val == 2000000000ULL);
  assert(test_stats_stub_find(&stub, "arm_dram_bw_bytes", &val) && val == 16000000000ULL);
  /* D33 / D36: socket power moved to host_power_socket; host_cpu_hw no longer emits it. */
  assert(!test_stats_stub_find(&stub, "dcgm_cpu_power_util_w", &val));
  assert(!test_stats_stub_find(&stub, "dcgm_cpu_power_limit_w", &val));

  /* Measured counts with nothing open (begin failed) change nothing either. */
  {
    struct arm_core_counts none;

    memset(&none, 0, sizeof(none));
    publish_arm_measured_stats(&g_dummy_stats, &none);
    for (k = 0; g_measured_only_keys[k] != NULL; k++)
      assert(!test_stats_stub_find(&stub, g_measured_only_keys[k], &val));
    assert(test_stats_stub_find(&stub, "aperf", &val) && val == 1000000000ULL);
  }
  test_stats_stub_unbind();
}

static void publish_fail_soft_then(const struct arm_core_counts *m, struct test_stats_stub *stub)
{
  reset_arm_arrays();
  s_ctr5[0] = 111ULL;
  s_aperf[0] = 111ULL;
  s_mperf[0] = 222ULL;
  test_stats_stub_reset(stub);
  test_stats_stub_bind(stub);
  publish_arm_cpu_stats(&g_dummy_stats, 0);
  publish_arm_measured_stats(&g_dummy_stats, m);
}

static void test_measured_cycles_overwrite_or_fail_soft(void)
{
  struct test_stats_stub stub;
  struct arm_core_counts m;
  unsigned long long val;

  /* O16: CYC open with lifetime > 0 overwrites all three keys. */
  memset(&m, 0, sizeof(m));
  m.have[ARM_CORE_CYC] = 1;
  m.life[ARM_CORE_CYC] = 5000ULL;
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_stub_find(&stub, "aperf", &val) && val == 5000ULL);
  assert(test_stats_stub_find(&stub, "mperf", &val) && val == 5000ULL);
  assert(test_stats_stub_find(&stub, "cpu_clock_est_cycles", &val) && val == 5000ULL);

  /* CYC open but still 0 (first tick, never scheduled): fail-soft stays. */
  m.life[ARM_CORE_CYC] = 0ULL;
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_stub_find(&stub, "aperf", &val) && val == 111ULL);
  assert(test_stats_stub_find(&stub, "mperf", &val) && val == 222ULL);
  assert(test_stats_stub_find(&stub, "cpu_clock_est_cycles", &val) && val == 111ULL);

  /* CYC not open: fail-soft stays even with a stale lifetime. */
  m.have[ARM_CORE_CYC] = 0;
  m.life[ARM_CORE_CYC] = 9999ULL;
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_stub_find(&stub, "aperf", &val) && val == 111ULL);

  /* W=48 aperf / mperf carry the lifetime modulo 2^48; the W=64 cycle key does not (O11). */
  m.have[ARM_CORE_CYC] = 1;
  m.life[ARM_CORE_CYC] = W48 + 7ULL;
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_stub_find(&stub, "aperf", &val) && val == 7ULL);
  assert(test_stats_stub_find(&stub, "mperf", &val) && val == 7ULL);
  assert(test_stats_stub_find(&stub, "cpu_clock_est_cycles", &val) && val == W48 + 7ULL);

  /* The fail-soft util x freq aperf / mperf are W=48 keys too: modulo 2^48, while the W=64
   * cpu_clock_est_cycles keeps the full estimate (O11). They used to go out unmasked. */
  m.have[ARM_CORE_CYC] = 0;
  reset_arm_arrays();
  s_ctr5[0] = W48 + 3ULL;
  s_aperf[0] = W48 + 3ULL;
  s_mperf[0] = 2 * W48 + 9ULL;
  test_stats_stub_reset(&stub);
  test_stats_stub_bind(&stub);
  publish_arm_cpu_stats(&g_dummy_stats, 0);
  publish_arm_measured_stats(&g_dummy_stats, &m);
  assert(test_stats_stub_find(&stub, "aperf", &val) && val == 3ULL);
  assert(test_stats_stub_find(&stub, "mperf", &val) && val == 9ULL);
  assert(test_stats_stub_find(&stub, "cpu_clock_est_cycles", &val) && val == W48 + 3ULL);
  test_stats_stub_unbind();
}

static void test_measured_keys_and_widths(void)
{
  struct test_stats_stub stub;
  struct arm_core_counts m;
  unsigned long long val;

  memset(&m, 0, sizeof(m));
  memset(m.have, 1, sizeof(m.have));
  m.life[ARM_CORE_CYC] = 100ULL;
  m.life[ARM_CORE_INS] = W48 + 5ULL;
  m.life[ARM_CORE_FP_DP] = W48 + 11ULL;
  m.life[ARM_CORE_FP_SP] = 22ULL;
  m.life[ARM_CORE_FP_HP] = 33ULL;
  m.life[ARM_CORE_FP_FIXED] = 400ULL;
  m.life[ARM_CORE_FP_SCALE] = 600ULL;
  m.life[ARM_CORE_SVE_INT8] = W48 + 8ULL;
  m.life[ARM_CORE_SVE_INT16] = 16ULL;
  publish_fail_soft_then(&m, &stub);
  /* D1 keys are W=64 software lifetimes: never wrapped. */
  assert(test_stats_stub_find(&stub, "arm_fp_dp_spec", &val) && val == W48 + 11ULL);
  assert(test_stats_stub_find(&stub, "arm_fp_sp_spec", &val) && val == 22ULL);
  assert(test_stats_stub_find(&stub, "arm_fp_hp_spec", &val) && val == 33ULL);
  /* Shared W=48 keys modulo 2^48. */
  assert(test_stats_stub_find(&stub, "instr_retired", &val) && val == 5ULL);
  assert(test_stats_stub_find(&stub, "arm_int8_ops", &val) && val == 8ULL);
  assert(test_stats_stub_find(&stub, "arm_int16_ops", &val) && val == 16ULL);
  /* arm_est_flops = FP_FIXED_OPS_SPEC + FP_SCALE_OPS_SPEC (measured FLOPs). */
  assert(test_stats_stub_find(&stub, "arm_est_flops", &val) && val == 1000ULL);
  /* Grace never fills the x86 FP_ARITH buckets. */
  assert(!test_stats_stub_find(&stub, "fp_arith_inst_retired_scalar_double", &val));

  /* Only one of FIXED / SCALE counted: arm_est_flops carries the missing event's sentinel. */
  m.have[ARM_CORE_FP_SCALE] = 0;
  test_stats_missing_reset();
  publish_fail_soft_then(&m, &stub);
  assert(!test_stats_stub_find(&stub, "arm_est_flops", &val));
  assert(test_stats_missing_code("arm_est_flops") == STATS_SENTINEL_NOT_PRESENT);
  assert(test_stats_stub_find(&stub, "arm_fp_dp_spec", &val));
  m.have[ARM_CORE_FP_SCALE] = 1;

  /* An interval that did not measure publishes the event's code instead of the lifetime:
   * NOT_SCHEDULED, COUNTER_RESET, READ_FAILED and the open errno codes. */
  test_stats_missing_reset();
  m.code[ARM_CORE_INS] = STATS_SENTINEL_NOT_SCHEDULED;
  m.code[ARM_CORE_FP_DP] = STATS_SENTINEL_COUNTER_RESET;
  m.code[ARM_CORE_FP_SP] = STATS_SENTINEL_READ_FAILED;
  m.code[ARM_CORE_FP_HP] = STATS_SENTINEL_PERMISSION_DENIED;
  m.code[ARM_CORE_FP_FIXED] = STATS_SENTINEL_PMU_BUSY;
  m.code[ARM_CORE_CYC] = STATS_SENTINEL_NOT_SCHEDULED;
  publish_fail_soft_then(&m, &stub);
  assert(!test_stats_stub_find(&stub, "instr_retired", &val));
  assert(test_stats_missing_code("instr_retired") == STATS_SENTINEL_NOT_SCHEDULED);
  assert(test_stats_missing_code("arm_fp_dp_spec") == STATS_SENTINEL_COUNTER_RESET);
  assert(test_stats_missing_code("arm_fp_sp_spec") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("arm_fp_hp_spec") == STATS_SENTINEL_PERMISSION_DENIED);
  assert(test_stats_missing_code("arm_est_flops") == STATS_SENTINEL_PMU_BUSY);
  assert(test_stats_stub_find(&stub, "arm_int16_ops", &val) && val == 16ULL);
  /* CYC unmeasured this tick: the fail-soft cycle estimate stays. */
  assert(test_stats_stub_find(&stub, "aperf", &val) && val == 111ULL);
  memset(m.code, 0, sizeof(m.code));

  /* NULL inputs are ignored. */
  publish_arm_measured_stats(NULL, &m);
  publish_arm_measured_stats(&g_dummy_stats, NULL);
  test_stats_stub_unbind();
}

/* Reduced on Grace: the five events outside the always-on set rotate, so their keys publish
 * ROTATED_OUT on the collects their group is out; contention gating (PMU_CONTENDED on FIXED /
 * SCALE) gives arm_est_flops -13 unless another failure of FIXED or SCALE wins (either order);
 * instructions keep publishing. */
static void test_reduced_and_contended_codes(void)
{
  static const struct {
    int event;
    const char *key;
  } rotated[] = {{ARM_CORE_FP_DP, "arm_fp_dp_spec"},
                 {ARM_CORE_FP_SP, "arm_fp_sp_spec"},
                 {ARM_CORE_FP_HP, "arm_fp_hp_spec"},
                 {ARM_CORE_SVE_INT8, "arm_int8_ops"},
                 {ARM_CORE_SVE_INT16, "arm_int16_ops"}};
  struct test_stats_stub stub;
  struct arm_core_counts m;
  unsigned long long val;
  size_t k;

  memset(&m, 0, sizeof(m));
  memset(m.have, 1, sizeof(m.have));
  memset(m.group, PERF_ROTATE_ALWAYS_ON, sizeof(m.group));
  m.life[ARM_CORE_INS] = 9ULL;
  m.life[ARM_CORE_FP_FIXED] = 4ULL;
  m.life[ARM_CORE_FP_SCALE] = 6ULL;
  for (k = 0; k < sizeof(rotated) / sizeof(rotated[0]); k++) {
    m.code[rotated[k].event] = STATS_SENTINEL_ROTATED_OUT;
    m.group[rotated[k].event] = 1;
  }
  test_stats_missing_reset();
  publish_fail_soft_then(&m, &stub);
  for (k = 0; k < sizeof(rotated) / sizeof(rotated[0]); k++) {
    assert(!test_stats_stub_find(&stub, rotated[k].key, &val));
    assert(test_stats_missing_code(rotated[k].key) == STATS_SENTINEL_ROTATED_OUT);
  }
  assert(test_stats_stub_find(&stub, "arm_est_flops", &val) && val == 10ULL);
  assert(test_stats_stub_find(&stub, "instr_retired", &val) && val == 9ULL);

  m.code[ARM_CORE_FP_FIXED] = m.code[ARM_CORE_FP_SCALE] = STATS_SENTINEL_PMU_CONTENDED;
  test_stats_missing_reset();
  publish_fail_soft_then(&m, &stub);
  assert(!test_stats_stub_find(&stub, "arm_est_flops", &val));
  assert(test_stats_missing_code("arm_est_flops") == STATS_SENTINEL_PMU_CONTENDED);
  assert(test_stats_stub_find(&stub, "instr_retired", &val));
  /* FIXED contended, SCALE read failed: READ_FAILED; and the other order. */
  m.code[ARM_CORE_FP_SCALE] = STATS_SENTINEL_READ_FAILED;
  test_stats_missing_reset();
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_missing_code("arm_est_flops") == STATS_SENTINEL_READ_FAILED);
  m.code[ARM_CORE_FP_FIXED] = STATS_SENTINEL_NOT_SCHEDULED;
  m.code[ARM_CORE_FP_SCALE] = STATS_SENTINEL_PMU_CONTENDED;
  test_stats_missing_reset();
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_missing_code("arm_est_flops") == STATS_SENTINEL_NOT_SCHEDULED);
  test_stats_stub_unbind();
}

/* One collect of a split arm_est_flops: FIXED in group 0, SCALE in group 1. Returns the code
 * published and the value in *val (0 when a sentinel). */
static enum stats_sentinel publish_split(struct arm_core_counts *m, enum stats_sentinel fixed,
                                         enum stats_sentinel scale, unsigned long long *val)
{
  struct test_stats_stub stub;
  enum stats_sentinel code;

  m->code[ARM_CORE_FP_FIXED] = (unsigned char)fixed;
  m->code[ARM_CORE_FP_SCALE] = (unsigned char)scale;
  test_stats_missing_reset();
  publish_fail_soft_then(m, &stub);
  *val = 0;
  code = test_stats_stub_find(&stub, "arm_est_flops", val)
             ? STATS_SENTINEL_OK
             : test_stats_missing_code("arm_est_flops");
  test_stats_stub_unbind();
  return code;
}

/* With FP_FIXED and FP_SCALE in different rotation groups, arm_est_flops is the sum of their last
 * measured lifetimes every collect. It is ROTATED_OUT until both measured once, then OK and
 * monotone whichever member counts; a failure or PMU_CONTENDED of a member still wins. */
static void test_est_flops_split_sum_monotone(void)
{
  struct arm_core_counts m;
  unsigned long long val, prev = 0;
  int i;

  memset(&m, 0, sizeof(m));
  m.have[ARM_CORE_FP_FIXED] = m.have[ARM_CORE_FP_SCALE] = 1;
  m.group[ARM_CORE_FP_FIXED] = 0;
  m.group[ARM_CORE_FP_SCALE] = 1;
  /* Collect 1: FIXED counts, SCALE has never measured. */
  m.life[ARM_CORE_FP_FIXED] = 100ULL;
  m.measured[ARM_CORE_FP_FIXED] = 1;
  assert(publish_split(&m, STATS_SENTINEL_OK, STATS_SENTINEL_ROTATED_OUT, &val) ==
         STATS_SENTINEL_ROTATED_OUT);
  /* Collects 2..7: the groups alternate; each sum is both last lifetimes. */
  for (i = 0; i < 6; i++) {
    int fixed_turn = i % 2 == 1;

    if (fixed_turn)
      m.life[ARM_CORE_FP_FIXED] += 80ULL;
    else
      m.life[ARM_CORE_FP_SCALE] += 50ULL;
    m.measured[ARM_CORE_FP_SCALE] = 1;
    assert(publish_split(&m, fixed_turn ? STATS_SENTINEL_OK : STATS_SENTINEL_ROTATED_OUT,
                         fixed_turn ? STATS_SENTINEL_ROTATED_OUT : STATS_SENTINEL_OK,
                         &val) == STATS_SENTINEL_OK);
    assert(val == m.life[ARM_CORE_FP_FIXED] + m.life[ARM_CORE_FP_SCALE]);
    assert(val >= prev);
    prev = val;
  }
  assert(prev == 100ULL + 3 * 80ULL + 3 * 50ULL);
  /* A failed member wins over the sum; PMU_CONTENDED too. */
  assert(publish_split(&m, STATS_SENTINEL_READ_FAILED, STATS_SENTINEL_ROTATED_OUT, &val) ==
         STATS_SENTINEL_READ_FAILED);
  assert(publish_split(&m, STATS_SENTINEL_ROTATED_OUT, STATS_SENTINEL_PMU_CONTENDED, &val) ==
         STATS_SENTINEL_PMU_CONTENDED);
  assert(publish_split(&m, STATS_SENTINEL_OK, STATS_SENTINEL_OK, &val) == STATS_SENTINEL_OK &&
         val == prev);
  printf("PASS arm_est_flops_split_sum_monotone\n");
}

/* FP_FIXED and FP_SCALE co-grouped: their group's rotated-out collects publish -14, never a sum
 * of old lifetimes, even after both measured; the active collect publishes the sum. */
static void test_est_flops_cogrouped_rotated_out(void)
{
  struct arm_core_counts m;
  unsigned long long val;

  memset(&m, 0, sizeof(m));
  m.have[ARM_CORE_FP_FIXED] = m.have[ARM_CORE_FP_SCALE] = 1;
  m.group[ARM_CORE_FP_FIXED] = m.group[ARM_CORE_FP_SCALE] = 1;
  m.measured[ARM_CORE_FP_FIXED] = m.measured[ARM_CORE_FP_SCALE] = 1;
  m.life[ARM_CORE_FP_FIXED] = 40ULL;
  m.life[ARM_CORE_FP_SCALE] = 2ULL;
  assert(publish_split(&m, STATS_SENTINEL_ROTATED_OUT, STATS_SENTINEL_ROTATED_OUT, &val) ==
         STATS_SENTINEL_ROTATED_OUT);
  assert(publish_split(&m, STATS_SENTINEL_OK, STATS_SENTINEL_OK, &val) == STATS_SENTINEL_OK &&
         val == 42ULL);
  /* A failure in the active collect still wins over the rotation code. */
  assert(publish_split(&m, STATS_SENTINEL_ROTATED_OUT, STATS_SENTINEL_NOT_SCHEDULED, &val) ==
         STATS_SENTINEL_NOT_SCHEDULED);
  printf("PASS arm_est_flops_cogrouped_rotated_out\n");
}

/* Schema option G: every key whose event rotates carries the plan's G (arm_est_flops when either
 * member rotates); always-on keys are cleared; NULL inputs are ignored. */
static void test_rotation_groups_schema_option(void)
{
  struct arm_core_plan plan;
  struct schema *sc = (struct schema *)&g_dummy_stats; /* the recorder never dereferences it */
  int e;

  plan.groups = 2;
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    plan.group[e] = PERF_ROTATE_ALWAYS_ON;
  plan.group[ARM_CORE_FP_DP] = 0;
  plan.group[ARM_CORE_SVE_INT16] = 1;
  plan.group[ARM_CORE_FP_SCALE] = 1;
  g_rot_n = 0;
  publish_arm_rotation_groups(sc, &plan);
  assert(rot_g("arm_fp_dp_spec") == 2 && rot_g("arm_int16_ops") == 2);
  assert(rot_g("arm_est_flops") == 2);
  assert(rot_g("instr_retired") == 0 && rot_g("arm_fp_sp_spec") == 0 && rot_g("arm_int8_ops") == 0);
  assert(rot_g("aperf") == -1 && rot_g("pmu_enabled_time") == -1);
  /* A later plan where nothing rotates clears every key. */
  plan.groups = 1;
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    plan.group[e] = PERF_ROTATE_ALWAYS_ON;
  publish_arm_rotation_groups(sc, &plan);
  assert(rot_g("arm_fp_dp_spec") == 0 && rot_g("arm_est_flops") == 0);
  g_rot_n = 0;
  publish_arm_rotation_groups(NULL, &plan);
  publish_arm_rotation_groups(sc, NULL);
  assert(g_rot_n == 0);
}

/* D6 (Phase 1b): the PMU time lifetimes are W=64 counters published whenever the CPU has an
 * open event; the solo-expected time only when the core's counter count is known. A CPU with
 * nothing open publishes none of them. */
static void test_publish_sharing_keys(void)
{
  struct test_stats_stub stub;
  struct arm_core_counts m;
  unsigned long long val;

  memset(&m, 0, sizeof(m));
  m.have_times = 1;
  m.have_solo = 1;
  m.pmu_enabled_ns = W48 + 9000ULL;
  m.pmu_running_ns = 2500ULL;
  m.pmu_solo_ns = 7000ULL;
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_stub_find(&stub, "pmu_enabled_time", &val) && val == W48 + 9000ULL);
  assert(test_stats_stub_find(&stub, "pmu_running_time", &val) && val == 2500ULL);
  assert(test_stats_stub_find(&stub, "pmu_solo_running_time", &val) && val == 7000ULL);

  /* Unknown counter count: no guessed baseline. */
  m.have_solo = 0;
  publish_fail_soft_then(&m, &stub);
  assert(test_stats_stub_find(&stub, "pmu_running_time", &val));
  assert(!test_stats_stub_find(&stub, "pmu_solo_running_time", &val));

  /* Nothing open: no sharing keys at all. */
  m.have_times = 0;
  m.have_solo = 1;
  publish_fail_soft_then(&m, &stub);
  assert(!test_stats_stub_find(&stub, "pmu_enabled_time", &val));
  assert(!test_stats_stub_find(&stub, "pmu_running_time", &val));
  assert(!test_stats_stub_find(&stub, "pmu_solo_running_time", &val));
  test_stats_stub_unbind();
}

int main(void)
{
  test_accumulate_from_util_sample();
  test_publish_never_synthesizes_instr_or_flops();
  test_measured_cycles_overwrite_or_fail_soft();
  test_measured_keys_and_widths();
  test_reduced_and_contended_codes();
  test_est_flops_split_sum_monotone();
  test_est_flops_cogrouped_rotated_out();
  test_rotation_groups_schema_option();
  test_publish_sharing_keys();
  printf("test_cpu_counter_arm_publish passed\n");
  return 0;
}

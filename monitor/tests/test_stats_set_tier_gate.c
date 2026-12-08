/* stats_set/stats_accumulate tier gating and str_collect_key_list hook alignment. */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "collect.h"
#include "collect_tier.h"
#include "schema.h"
#include "stats.h"
#include "stats_registry.h"

struct stats_type *const stats_type_table[] = {NULL};
const size_t stats_type_nr = 0;
static struct stats_type g_type;
static unsigned long long g_vals[5];
static unsigned char g_state[5];
static char g_stats_storage[sizeof(struct stats) + 16];
static struct stats *g_stats;

static void setup_host_mem_type(void)
{
  memset(&g_type, 0, sizeof(g_type));
  snprintf(g_type.st_name, sizeof(g_type.st_name), "%s", "host_mem");
  assert(schema_init(&g_type.st_schema, "mem_total mem_free active inactive dirty") == 0);
  collect_tier_set_enabled(1);
  collect_tier_apply_to_type(&g_type);
  memset(g_vals, 0, sizeof(g_vals));
  memset(g_state, STATS_SENTINEL_NOT_UPDATED, sizeof(g_state));
  memset(g_stats_storage, 0, sizeof(g_stats_storage));
  g_stats = (struct stats *)g_stats_storage;
  g_stats->s_type = &g_type;
  g_stats->s_val = g_vals;
  g_stats->s_val_state = g_state;
  strcpy(g_stats->s_dev, "-");
}

static void test_stats_set_skips_slow_on_fast_phase(void)
{
  setup_host_mem_type();
  collect_tier_set_phase(COLLECT_FAST_ONLY);

  stats_set(g_stats, "mem_total", 100ULL);
  stats_set(g_stats, "inactive", 50ULL);

  assert(g_vals[0] == 100ULL);
  assert(g_state[0] == STATS_SENTINEL_OK);
  assert(g_vals[3] == 0ULL);
  assert(g_state[3] == STATS_SENTINEL_NOT_UPDATED);

  collect_tier_set_phase(COLLECT_FULL);
  stats_set(g_stats, "inactive", 50ULL);
  assert(g_vals[3] == 50ULL);
  assert(g_state[3] == STATS_SENTINEL_OK);

  schema_destroy(&g_type.st_schema);
}

static void test_stats_accumulate_skips_slow_on_fast_phase(void)
{
  setup_host_mem_type();
  collect_tier_set_phase(COLLECT_FULL);
  stats_set(g_stats, "dirty", 10ULL);

  collect_tier_set_phase(COLLECT_FAST_ONLY);
  stats_accumulate(g_stats, "dirty", 5ULL);
  assert(g_vals[4] == 10ULL);

  collect_tier_set_phase(COLLECT_FULL);
  stats_accumulate(g_stats, "dirty", 5ULL);
  assert(g_vals[4] == 15ULL);

  schema_destroy(&g_type.st_schema);
}

static int tier_key_active_hook(void *ctx, struct stats *stats, const char *key)
{
  int idx;

  (void)ctx;
  if (stats == NULL || key == NULL)
    return 1;
  idx = schema_ref(&stats->s_type->st_schema, key);
  if (idx < 0)
    return 1;
  return collect_tier_key_active(stats->s_type, idx);
}

static void test_str_collect_key_list_uses_runtime_hook(void)
{
  setup_host_mem_type();
  collect_tier_set_phase(COLLECT_FAST_ONLY);
  collect_set_key_active_hook(tier_key_active_hook, NULL);

  assert(str_collect_key_list("100 200 300 400", g_stats, "mem_total", "mem_free", "active",
                              "inactive", NULL) == 4);
  assert(g_vals[0] == 100ULL);
  assert(g_vals[1] == 200ULL);
  assert(g_vals[2] == 300ULL);
  assert(g_vals[3] == 0ULL);

  collect_set_key_active_hook(NULL, NULL);
  schema_destroy(&g_type.st_schema);
}

static void test_tier_disabled_stores_all_keys(void)
{
  setup_host_mem_type();
  collect_tier_set_enabled(0);
  collect_tier_set_phase(COLLECT_FAST_ONLY);

  stats_set(g_stats, "inactive", 77ULL);
  assert(g_vals[3] == 77ULL);

  collect_tier_set_enabled(1);
  schema_destroy(&g_type.st_schema);
}

/* The FLOP keys are fast-tier: a contention-gated interval stores PMU_CONTENDED on every tick,
 * @fast and @full alike, while the slow util key waits for the full phase. */
static void test_contended_flop_keys_stored_every_tick(void)
{
  static unsigned long long vals[3];
  static unsigned char state[3];
  static char storage[sizeof(struct stats) + 16];
  static struct stats_type type;
  struct stats *st = (struct stats *)storage;
  int phase;

  memset(&type, 0, sizeof(type));
  snprintf(type.st_name, sizeof(type.st_name), "%s", "host_cpu_hw");
  assert(schema_init(&type.st_schema, "cpu_util_total_accum_us fp_ops_retired arm_est_flops") == 0);
  collect_tier_set_enabled(1);
  collect_tier_apply_to_type(&type);
  memset(storage, 0, sizeof(storage));
  st->s_type = &type;
  st->s_val = vals;
  st->s_val_state = state;
  strcpy(st->s_dev, "0");
  for (phase = 0; phase < 2; phase++) {
    memset(state, STATS_SENTINEL_NOT_UPDATED, sizeof(state));
    collect_tier_set_phase(phase == 0 ? COLLECT_FAST_ONLY : COLLECT_FULL);
    stats_set(st, "cpu_util_total_accum_us", 7ULL);
    stats_set_missing(st, "fp_ops_retired", STATS_SENTINEL_PMU_CONTENDED);
    stats_set_missing(st, "arm_est_flops", STATS_SENTINEL_PMU_CONTENDED);
    assert(state[1] == STATS_SENTINEL_PMU_CONTENDED && state[2] == STATS_SENTINEL_PMU_CONTENDED);
    assert(state[0] == (phase == 0 ? STATS_SENTINEL_NOT_UPDATED : STATS_SENTINEL_OK));
  }
  schema_destroy(&type.st_schema);
}

int main(void)
{
  test_stats_set_skips_slow_on_fast_phase();
  test_stats_accumulate_skips_slow_on_fast_phase();
  test_str_collect_key_list_uses_runtime_hook();
  test_tier_disabled_stores_all_keys();
  test_contended_flop_keys_stored_every_tick();
  collect_tier_set_enabled(0);
  collect_tier_set_phase(COLLECT_FULL);
  printf("test_stats_set_tier_gate passed\n");
  return 0;
}

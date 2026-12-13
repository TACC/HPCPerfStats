/* Fault coverage for cpu_counter_metrics.c (built with -DDEBUG in every build). Each backend
 * compiles one site: whatever the backend did not set this cycle is NOT_PRESENT. On x86 that is
 * every key when no core counter opened, else every key the publish left unset; on the aarch64 arm
 * backend every measured key without a core PMU. The backend reader and publish are stubbed so the
 * collect path runs without a core PMU. Begin also hands the banner the effective / requested
 * cpu_counter_mode (n/a unless the core reader resolved a mode) and end resets it to n/a; begin
 * passes the requested mode and the contention settings to the reader, and every collect calls
 * the reader's contention node hook once after the CPU loop. Begin publishes the core plan's
 * schema G (also after a failed begin), and a holder re-plan in the tick republishes it with the
 * banner. */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "collect_tier.h"
#include "cpu_counter_metrics.h"
#include "cpu_counter_mode.h"
#include "schema.h"
#include "stats.h"
#include "stats_registry.h"

extern struct stats_type cpu_counter_metrics_stats_type;

struct stats_type *const stats_type_table[] = {&cpu_counter_metrics_stats_type};
const size_t stats_type_nr = 1;
int nr_cpus = 2;
int n_pmcs;
processor_t processor;
enum cpu_counter_mode cpu_counter_mode;
int pmu_contention_window = 7;
double pmu_contention_threshold = 0.8;
double pmu_contention_hold = 0.0;
double pmu_contention_hold_effective = 900.0;
static int g_ticks; /* contention node hook calls */

static char g_banner_eff[16];
static char g_banner_req[16];

void stats_format_set_cpu_counter_mode(const char *effective, const char *requested)
{
  snprintf(g_banner_eff, sizeof(g_banner_eff), "%s", effective);
  snprintf(g_banner_req, sizeof(g_banner_req), "%s", requested);
}

static unsigned int g_banner_rotated;

void stats_format_set_cpu_counter_rotated(unsigned int groups)
{
  g_banner_rotated = groups;
}

/* No core rotator is registered here, so the banner always says one group. */
static void assert_banner(const char *eff, const char *req)
{
  assert(strcmp(g_banner_eff, eff) == 0);
  assert(strcmp(g_banner_req, req) == 0);
  assert(g_banner_rotated == 1);
}

#ifdef MONITOR_CPU_BACKEND_ARM
#include "arm_core_perf.h"
#include "cpu_counter_metrics_arm_publish.h"

static int g_arm_ready; /* begin succeeds */
static int g_arm_open;  /* begin succeeded and no cleanup since */
static enum cpu_counter_mode g_arm_mode;
static struct arm_core_perf_cfg g_arm_cfg;

int arm_core_perf_begin(int ncpus, const struct arm_core_perf_cfg *cfg)
{
  (void)ncpus;
  g_arm_cfg = *cfg;
  g_arm_open = g_arm_ready;
  return g_arm_ready ? 0 : -1;
}

int arm_core_perf_ready(void)
{
  return g_arm_open;
}

enum cpu_counter_mode arm_core_perf_mode(void)
{
  return g_arm_open ? g_arm_mode : CPU_COUNTER_MODE_AUTO;
}

enum pmu_contention_change arm_core_perf_contention_tick(void)
{
  g_ticks++;
  return PMU_CONTENTION_NONE;
}

void arm_core_perf_collect_cpu(int cpu, struct arm_core_counts *out)
{
  (void)cpu;
  (void)out;
}

void arm_core_perf_cleanup(void)
{
  g_arm_open = 0;
}

void arm_accumulate_from_util_sample(int i, const struct arm_cpu_sample *sample, long long delta_us)
{
  (void)i;
  (void)sample;
  (void)delta_us;
}

void publish_arm_cpu_stats(struct stats *stats, int cpu)
{
  (void)cpu;
  stats_set(stats, "cpu_clock_est_cycles", 1);
}

void publish_arm_measured_stats(struct stats *stats, const struct arm_core_counts *m)
{
  (void)stats;
  (void)m;
}

static int g_replan_pending; /* the reader's next take_replan answer */
static int g_rotation_publishes;

/* Begin's (and a re-plan's) schema G hand-off: nothing rotates here. */
void arm_core_perf_plan(struct arm_core_plan *out)
{
  memset(out, 0, sizeof(*out));
  out->groups = 1;
}

void publish_arm_rotation_groups(struct schema *sc, const struct arm_core_plan *plan)
{
  (void)sc;
  (void)plan;
  g_rotation_publishes++;
}

int arm_core_perf_take_replan(void)
{
  int r = g_replan_pending;

  g_replan_pending = 0;
  return r;
}

static void test_backend_marks_unset_keys(void)
{
  struct stats *cpu0;

  /* No core PMU: the banner says n/a whatever the conf asks; the schema G is still published
   * after the failed begin (G 1 clears every key's option). */
  g_arm_ready = 0;
  g_rotation_publishes = 0;
  cpu_counter_mode = CPU_COUNTER_MODE_FULL;
  assert(cpu_counter_metrics_stats_type.st_begin(&cpu_counter_metrics_stats_type) == 0);
  assert_banner("n/a", "full");
  assert(g_arm_cfg.mode == CPU_COUNTER_MODE_FULL);
  assert(g_rotation_publishes == 1);
  stats_type_mark_not_updated(&cpu_counter_metrics_stats_type);
  g_ticks = 0;
  cpu_counter_metrics_stats_type.st_collect(&cpu_counter_metrics_stats_type);
  assert(g_ticks == 1 && g_rotation_publishes == 1);
  /* A holder re-plan in the tick: the schema G and the banner follow it once. */
  g_replan_pending = 1;
  g_banner_rotated = 0;
  stats_type_mark_not_updated(&cpu_counter_metrics_stats_type);
  cpu_counter_metrics_stats_type.st_collect(&cpu_counter_metrics_stats_type);
  assert(g_rotation_publishes == 2 && g_banner_rotated == 1 && g_replan_pending == 0);
  cpu0 = get_current_stats(&cpu_counter_metrics_stats_type, "0");
  assert(cpu0->s_val_state[schema_ref(&cpu0->s_type->st_schema, "instr_retired")] ==
         STATS_SENTINEL_NOT_PRESENT);
  assert(cpu0->s_val_state[schema_ref(&cpu0->s_type->st_schema, "cpu_clock_est_cycles")] ==
         STATS_SENTINEL_OK);
  cpu_counter_metrics_stats_type.st_end(&cpu_counter_metrics_stats_type);

  /* Grace resolves a mode like x86: conf auto at the stock interval runs reduced, and the reader
   * gets the requested mode and the contention settings in force. */
  g_arm_ready = 1;
  g_arm_mode = CPU_COUNTER_MODE_REDUCED;
  cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
  assert(cpu_counter_metrics_stats_type.st_begin(&cpu_counter_metrics_stats_type) == 0);
  assert_banner("reduced", "auto");
  assert(g_arm_cfg.mode == CPU_COUNTER_MODE_AUTO);
  assert(g_arm_cfg.contention.window == 7 && g_arm_cfg.contention.threshold == 0.8);
  assert(g_arm_cfg.contention.hold_s == 900.0);
  cpu_counter_metrics_stats_type.st_end(&cpu_counter_metrics_stats_type);
  assert_banner("n/a", "auto");

  /* The packaged aarch64 conf (cpu_counter_mode full): banner full full. */
  g_arm_mode = CPU_COUNTER_MODE_FULL;
  cpu_counter_mode = CPU_COUNTER_MODE_FULL;
  assert(cpu_counter_metrics_stats_type.st_begin(&cpu_counter_metrics_stats_type) == 0);
  assert_banner("full", "full");
  cpu_counter_metrics_stats_type.st_end(&cpu_counter_metrics_stats_type);
  g_arm_ready = 0;
  cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
}
#else
#include "cpu_counter_metrics_x86_publish.h"
#include "x86_core_perf.h"

static int g_x86_ready; /* begin succeeds */
static int g_x86_open;  /* begin succeeded and no cleanup since */
static enum cpu_counter_mode g_x86_mode;
static struct x86_core_perf_cfg g_x86_cfg;

int x86_core_perf_begin(int ncpus, processor_t proc, const struct x86_core_perf_cfg *cfg)
{
  (void)ncpus;
  (void)proc;
  g_x86_cfg = *cfg;
  g_x86_open = g_x86_ready;
  return g_x86_ready ? 0 : -1;
}

int x86_core_perf_ready(void)
{
  return g_x86_ready;
}

enum cpu_counter_mode x86_core_perf_mode(void)
{
  return g_x86_open ? g_x86_mode : CPU_COUNTER_MODE_AUTO;
}

void x86_core_perf_collect_cpu(int cpu, struct x86_core_counts *out)
{
  (void)cpu;
  memset(out, 0, sizeof(*out));
}

void x86_core_perf_cleanup(void)
{
  g_x86_open = 0;
}

enum pmu_contention_change x86_core_perf_contention_tick(void)
{
  g_ticks++;
  return PMU_CONTENTION_NONE;
}

void publish_x86_measured_stats(struct stats *stats, const struct x86_core_counts *c, int is_amd)
{
  (void)c;
  (void)is_amd;
  stats_set(stats, "instr_retired", 1);
}

static int g_replan_pending; /* the reader's next take_replan answer */
static int g_rotation_publishes;

/* Begin's (and a re-plan's) schema G hand-off: nothing rotates here. */
void x86_core_perf_plan(struct x86_core_plan *out)
{
  memset(out, 0, sizeof(*out));
  out->groups = 1;
}

void publish_x86_rotation_groups(struct schema *sc, const struct x86_core_plan *plan, int is_amd)
{
  (void)sc;
  (void)plan;
  (void)is_amd;
  g_rotation_publishes++;
}

int x86_core_perf_take_replan(void)
{
  int r = g_replan_pending;

  g_replan_pending = 0;
  return r;
}

static unsigned int state_of(struct stats *s, const char *key)
{
  int i = schema_ref(&s->s_type->st_schema, key);

  assert(i >= 0);
  return s->s_val_state[i];
}

static void collect_cycle(void)
{
  stats_type_mark_not_updated(&cpu_counter_metrics_stats_type);
  cpu_counter_metrics_stats_type.st_collect(&cpu_counter_metrics_stats_type);
}

static void test_backend_marks_unset_keys(void)
{
  struct stats *cpu1;

  /* No core counter opened: every key of every CPU row is NOT_PRESENT; the banner says n/a; the
   * schema G is still published (G 1 clears every key's option). */
  g_x86_ready = 0;
  g_rotation_publishes = 0;
  cpu_counter_mode = CPU_COUNTER_MODE_REDUCED;
  assert(cpu_counter_metrics_stats_type.st_begin(&cpu_counter_metrics_stats_type) == 0);
  assert_banner("n/a", "reduced");
  assert(g_rotation_publishes == 1);
  g_ticks = 0;
  collect_cycle();
  assert(g_ticks == 1 && g_rotation_publishes == 1); /* no re-plan: nothing republished */
  /* A holder re-plan in the tick: the schema G and the banner follow it once. */
  g_replan_pending = 1;
  g_banner_rotated = 0;
  collect_cycle();
  assert(g_rotation_publishes == 2 && g_banner_rotated == 1 && g_replan_pending == 0);
  collect_cycle();
  assert(g_rotation_publishes == 2);
  cpu1 = get_current_stats(&cpu_counter_metrics_stats_type, "1");
  for (size_t k = 0; k < cpu1->s_type->st_schema.sc_len; k++)
    assert(cpu1->s_val_state[k] == STATS_SENTINEL_NOT_PRESENT);

  /* Counters open: the reader gets the requested mode and n_pmcs, the banner the resolved mode;
   * the published key keeps its value, the rest are NOT_PRESENT. */
  g_x86_ready = 1;
  g_x86_mode = CPU_COUNTER_MODE_FULL;
  cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
  n_pmcs = 4;
  assert(cpu_counter_metrics_stats_type.st_begin(&cpu_counter_metrics_stats_type) == 0);
  assert(g_x86_cfg.mode == CPU_COUNTER_MODE_AUTO && g_x86_cfg.gp_counters == 4);
  assert(g_x86_cfg.contention.window == 7 && g_x86_cfg.contention.threshold == 0.8);
  assert(g_x86_cfg.contention.hold_s == 900.0);
  assert_banner("full", "auto");
  collect_cycle();
  assert(state_of(cpu1, "instr_retired") == STATS_SENTINEL_OK);
  assert(state_of(cpu1, "aperf") == STATS_SENTINEL_NOT_PRESENT);
  assert(state_of(cpu1, "cpu_util_user_accum_us") == STATS_SENTINEL_NOT_PRESENT);

  /* Teardown (SIGHUP, or host_cpu_hw disabled on reload): no effective mode any more. */
  cpu_counter_metrics_stats_type.st_end(&cpu_counter_metrics_stats_type);
  assert_banner("n/a", "auto");
  g_x86_ready = 0;
}
#endif

int main(void)
{
  assert(stats_type_init(&cpu_counter_metrics_stats_type) == 0);
  collect_tier_apply_to_type(&cpu_counter_metrics_stats_type);
  cpu_counter_metrics_stats_type.st_enabled = 1;
  test_backend_marks_unset_keys();
  stats_type_destroy(&cpu_counter_metrics_stats_type);
  printf("test_fault_inject_cpu passed\n");
  return 0;
}

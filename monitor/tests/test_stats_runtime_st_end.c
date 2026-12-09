/* st_end teardown hook: stats_type_destroy (daemon teardown on SIGHUP and shutdown) runs st_end
 * once per enabled type that has one, a reload begins the type only after its end, and repeated
 * reloads hold no more than one begin's resources. Also: the x86 uncore end closes every fd but
 * keeps rows and lifetimes for the next attach, and every collector st_end is safe before begin. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "collect.h"
#include "cpu_counter_mode.h"
#include "cpuid.h"
#include "stats.h"
#include "stats_runtime.h"
#include "test_fake_perf.h"
#include "x86_uncore_perf.h"

#define N_TYPES 4
#define MAX_EVENTS 64

enum { T_HEAP, T_PLAIN, T_FAIL, T_OFF };

static struct stats_type g_types[N_TYPES];
struct stats_type *const stats_type_table[N_TYPES] = {&g_types[0], &g_types[1], &g_types[2],
                                                      &g_types[3]};
const size_t stats_type_nr = N_TYPES;

processor_t processor = PROCESSOR_UNKNOWN;
enum cpu_counter_mode cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
int nr_cpus = 1;
char jobid[80] = "-";

extern struct stats_type intel_skx_imc_stats_type, intel_icx_imc_stats_type,
    intel_spr_imc_stats_type, intel_emr_imc_stats_type, intel_gnr_imc_stats_type,
    intel_srf_imc_stats_type, amd_x86_uncore_df_rome_stats_type, amd_x86_uncore_df_milan_stats_type,
    amd_x86_uncore_df_genoa_stats_type, amd_x86_uncore_df_turin_stats_type, intel_rapl_stats_type,
    amd64_rapl_stats_type, arm_power_socket_stats_type, arm_imc_stats_type;

/* "b<idx>" / "e<idx>" in call order. */
static char g_events[MAX_EVENTS][4];
static int g_n_events;
static int g_end_calls[N_TYPES];
static void *g_heap;

void cpu_stats_invalidate_file_caches(void) {}
void net_stats_invalidate_iface_cache(void) {}
void auto_disable_optional_stats_by_lspci(void) {}
void collect_set_key_active_hook(collect_key_active_fn fn, void *ctx)
{
  (void)fn;
  (void)ctx;
}

static int type_index(const struct stats_type *type)
{
  int i;

  for (i = 0; i < N_TYPES; i++)
    if (type == &g_types[i])
      return i;
  assert(0);
  return -1;
}

static void log_event(char kind, const struct stats_type *type)
{
  assert(g_n_events < MAX_EVENTS);
  snprintf(g_events[g_n_events++], sizeof(g_events[0]), "%c%d", kind, type_index(type));
}

static int heap_begin(struct stats_type *type)
{
  log_event('b', type);
  assert(g_heap == NULL); /* a begin never sees the previous begin's heap */
  g_heap = malloc(4096);
  assert(g_heap != NULL);
  return 0;
}

static void counting_end(struct stats_type *type)
{
  log_event('e', type);
  g_end_calls[type_index(type)]++;
  if (type == &g_types[T_HEAP]) {
    free(g_heap);
    g_heap = NULL;
  }
}

static int plain_begin(struct stats_type *type)
{
  log_event('b', type);
  return 0;
}

static int failing_begin(struct stats_type *type)
{
  log_event('b', type);
  type->st_enabled = 0;
  return -1;
}

static void noop_collect(struct stats_type *type)
{
  (void)type;
}

static void set_type(int i, const char *name, int (*begin)(struct stats_type *),
                     void (*end)(struct stats_type *))
{
  snprintf(g_types[i].st_name, sizeof(g_types[i].st_name), "%s", name);
  g_types[i].st_schema_def = "k0 k1";
  g_types[i].st_begin = begin;
  g_types[i].st_collect = noop_collect;
  g_types[i].st_end = end;
}

static void arrange(const char *disable_csv)
{
  memset(g_types, 0, sizeof(g_types));
  set_type(T_HEAP, "t_heap", heap_begin, counting_end);
  set_type(T_PLAIN, "t_plain", plain_begin, NULL);
  set_type(T_FAIL, "t_fail", failing_begin, counting_end);
  set_type(T_OFF, "t_off", plain_begin, counting_end);
  memset(g_events, 0, sizeof(g_events));
  memset(g_end_calls, 0, sizeof(g_end_calls));
  g_n_events = 0;
  unsetenv("HPCPERFSTATS_DISABLE_TYPES");
  stats_runtime_daemon_set_type_controls("default", disable_csv);
}

static int event_at(const char *ev)
{
  int i;

  for (i = 0; i < g_n_events; i++)
    if (strcmp(g_events[i], ev) == 0)
      return i;
  return -1;
}

static void test_teardown_ends_each_enabled_type_once(void)
{
  arrange("t_off");
  assert(stats_runtime_daemon_ensure_types() == 0);
  assert(g_heap != NULL && event_at("b3") < 0);
  stats_runtime_daemon_reset_types();
  assert(g_end_calls[T_HEAP] == 1);
  assert(g_end_calls[T_FAIL] == 0); /* begin failed and disabled it */
  assert(g_end_calls[T_OFF] == 0);  /* disabled by config, never begun */
  assert(g_heap == NULL);
  /* A second teardown (shutdown after reload) does not end again. */
  stats_runtime_daemon_reset_types();
  assert(g_end_calls[T_HEAP] == 1);
}

/* Expected call order for begin -> SIGHUP teardown -> begin: every end of the teardown precedes
 * every begin of the reload (heap_begin also asserts it never sees the previous begin's heap). */
static void test_reload_begins_after_end(void)
{
  static const char *const want[] = {"b0", "b1", "b2", "b3", "e0", "e3", "b0", "b1", "b2", "b3"};
  size_t i;

  arrange(NULL);
  assert(stats_runtime_daemon_ensure_types() == 0);
  stats_runtime_daemon_reset_types();
  assert(stats_runtime_daemon_ensure_types() == 0);
  assert(g_n_events == (int)(sizeof(want) / sizeof(want[0])));
  for (i = 0; i < sizeof(want) / sizeof(want[0]); i++)
    assert(strcmp(g_events[i], want[i]) == 0);
  stats_runtime_daemon_reset_types();
  assert(g_heap == NULL && g_end_calls[T_HEAP] == 2 && g_end_calls[T_OFF] == 2);
}

static void test_reload_that_disables_type_releases_it(void)
{
  arrange(NULL);
  assert(stats_runtime_daemon_ensure_types() == 0);
  assert(g_heap != NULL);
  stats_runtime_daemon_reset_types();
  stats_runtime_daemon_set_type_controls("default", "t_heap");
  assert(stats_runtime_daemon_ensure_types() == 0);
  assert(g_heap == NULL && g_end_calls[T_HEAP] == 1);
  stats_runtime_daemon_reset_types();
  assert(g_end_calls[T_HEAP] == 1);
}

/* Valgrind (run_valgrind_check.sh) sees no growth: every begin's heap is freed by its end. */
static void test_repeated_reload_holds_one_begin(void)
{
  int i;

  arrange(NULL);
  for (i = 0; i < 50; i++) {
    g_n_events = 0;
    assert(stats_runtime_daemon_ensure_types() == 0);
    stats_runtime_daemon_reset_types();
    assert(g_heap == NULL);
  }
  assert(g_end_calls[T_HEAP] == 50);
}

static void test_collector_ends_safe_before_begin(void)
{
  struct stats_type *const types[] = {
      &intel_skx_imc_stats_type,
      &intel_icx_imc_stats_type,
      &intel_spr_imc_stats_type,
      &intel_emr_imc_stats_type,
      &intel_gnr_imc_stats_type,
      &intel_srf_imc_stats_type,
      &amd_x86_uncore_df_rome_stats_type,
      &amd_x86_uncore_df_milan_stats_type,
      &amd_x86_uncore_df_genoa_stats_type,
      &amd_x86_uncore_df_turin_stats_type,
      &intel_rapl_stats_type,
      &amd64_rapl_stats_type,
      &arm_power_socket_stats_type,
      &arm_imc_stats_type,
  };
  size_t i;

  for (i = 0; i < sizeof(types) / sizeof(types[0]); i++) {
    assert(types[i]->st_begin != NULL && types[i]->st_end != NULL);
    (*types[i]->st_end)(types[i]);
    (*types[i]->st_end)(types[i]);
  }
}

static char g_root[512];
static char g_devs[600];
static char g_cpus[600];

static void add_pmu_file(const char *pmu, const char *sub, const char *content)
{
  char rel[256];

  snprintf(rel, sizeof(rel), "devices/%s/%s", pmu, sub);
  fake_sysfs_write(g_root, rel, content);
}

/* The end closes every fd but keeps the rows, so the next attach (re-begin) keeps lifetimes. */
static void test_uncore_end_keeps_lifetimes(void)
{
  struct x86_uncore_perf u = X86_UNCORE_PERF_INIT(&x86_uncore_profile_imc_icx);
  int r, w;

  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_devs, sizeof(g_devs), "%s/devices", g_root);
  snprintf(g_cpus, sizeof(g_cpus), "%s/cpu", g_root);
  fake_sysfs_mkdir(g_root, "cpu");
  add_pmu_file("uncore_imc_0", "type", "20\n");
  add_pmu_file("uncore_imc_0", "cpumask", "0\n");
  add_pmu_file("uncore_imc_0", "format/event", "config:0-7\n");
  add_pmu_file("uncore_imc_0", "format/umask", "config:8-15\n");
  u.devices_dir = g_devs;
  u.cpu_dir = g_cpus;
  u.open_fn = fake_perf_open;
  assert(x86_uncore_perf_attach(&u) == 1 && u.n_open == 2);
  r = fake_perf_find(20, 0x0f04, 0);
  w = fake_perf_find(20, 0x3004, 0);
  fake_perf_push(r, 0, 0, 0);
  fake_perf_push(w, 0, 0, 0);
  x86_uncore_perf_read(&u);
  fake_perf_push(r, 77, 5, 5);
  fake_perf_push(w, 0, 5, 5);
  x86_uncore_perf_read(&u);
  x86_uncore_perf_end(&u);
  assert(fake_perf_closed(r) && fake_perf_closed(w));
  assert(u.n == 1 && u.n_open == 0 && u.dev[0].ctr == NULL);
  assert(u.dev[0].life[0] == 77);
  x86_uncore_perf_read(&u); /* no counters: must not touch the freed table */
  x86_uncore_perf_end(&u);
  assert(x86_uncore_perf_attach(&u) == 1 && u.n_open == 2);
  assert(strcmp(u.dev[0].name, "mdev0") == 0 && u.dev[0].life[0] == 77);
  x86_uncore_perf_close(&u);
  fake_sysfs_rm(g_root);
  fake_perf_reset();
}

int main(void)
{
  test_teardown_ends_each_enabled_type_once();
  test_reload_begins_after_end();
  test_reload_that_disables_type_releases_it();
  test_repeated_reload_holds_one_begin();
  test_collector_ends_safe_before_begin();
  test_uncore_end_keeps_lifetimes();
  stats_runtime_daemon_set_type_controls(NULL, NULL);
  printf("test_stats_runtime_st_end passed\n");
  return 0;
}

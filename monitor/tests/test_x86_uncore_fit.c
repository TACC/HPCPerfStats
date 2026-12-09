/* AMD uncore fit gate (amd_uncore_fit) on a fake sysfs tree with pipe-backed perf fds: Genoa /
 * Turin rows from the amd_umc_<N> PMUs, the amd_df Zen4 / Zen5 fallback, every cpu_counter_mode
 * cell of Rome and Milan, the amd_df interval read only by auto, Intel IMC unchanged, the begin
 * verdict line and a SIGHUP re-decision. The stats setters and the log are recorded here; each
 * case prints one "PASS <case>" line. */
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "amd_x86_uncore_df.h"
#include "cpu_counter_mode.h"
#include "monitor_log.h"
#include "stats.h"
#include "test_fake_perf.h"
#include "x86_uncore_perf.h"

#define MAX_RECS 512
#define DF_TYPE 11
#define UMC_TYPE0 100
#define TICK_1MS 1000000LL

processor_t processor = PROCESSOR_UNKNOWN;
enum cpu_counter_mode cpu_counter_mode = CPU_COUNTER_MODE_AUTO;

struct rec {
  char dev[24];
  char key[32];
  unsigned long long val;
  int code; /* 0 = value set, else the sentinel */
};

static struct rec g_recs[MAX_RECS];
static int g_n_recs;
static struct stats *g_rows[X86_UNCORE_MAX_DEVS];
static int g_n_rows;
static char g_info[4096];
static char g_warn[4096];
static int g_n_warn;

static void log_append(char *buf, size_t cap, const char *fmt, va_list ap)
{
  size_t n = strlen(buf);

  if (n < cap)
    vsnprintf(buf + n, cap - n, fmt, ap);
}

void monitor_log_info(const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  log_append(g_info, sizeof(g_info), fmt, ap);
  va_end(ap);
}

void monitor_log_warn(const char *fmt, ...)
{
  va_list ap;

  g_n_warn++;
  va_start(ap, fmt);
  log_append(g_warn, sizeof(g_warn), fmt, ap);
  va_end(ap);
}

void monitor_log_error(const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  log_append(g_warn, sizeof(g_warn), fmt, ap);
  va_end(ap);
}

#ifdef DEBUG
void monitor_log_debug(const char *fmt, ...)
{
  (void)fmt;
}
#endif

struct stats *get_current_stats(struct stats_type *type, const char *dev)
{
  struct stats *s;
  int i;

  (void)type;
  for (i = 0; i < g_n_rows; i++)
    if (strcmp(g_rows[i]->s_dev, dev) == 0)
      return g_rows[i];
  assert(g_n_rows < X86_UNCORE_MAX_DEVS);
  s = calloc(1, sizeof(*s) + strlen(dev) + 1);
  assert(s != NULL);
  memcpy(s->s_dev, dev, strlen(dev) + 1);
  g_rows[g_n_rows++] = s;
  return s;
}

static struct rec *rec_slot(const char *dev, const char *key)
{
  int i;

  for (i = 0; i < g_n_recs; i++)
    if (strcmp(g_recs[i].dev, dev) == 0 && strcmp(g_recs[i].key, key) == 0)
      return &g_recs[i];
  assert(g_n_recs < MAX_RECS);
  snprintf(g_recs[g_n_recs].dev, sizeof(g_recs[0].dev), "%s", dev);
  snprintf(g_recs[g_n_recs].key, sizeof(g_recs[0].key), "%s", key);
  g_recs[g_n_recs].code = -1;
  return &g_recs[g_n_recs++];
}

void stats_set(struct stats *stats, const char *key, unsigned long long val)
{
  struct rec *r = rec_slot(stats->s_dev, key);

  r->val = val;
  r->code = 0;
}

void(stats_set_missing)(struct stats *stats, const char *key, enum stats_sentinel code)
{
  rec_slot(stats->s_dev, key)->code = (int)code;
}

static unsigned long long val_of(const char *dev, const char *key)
{
  struct rec *r = rec_slot(dev, key);

  assert(r->code == 0);
  return r->val;
}

static int code_of(const char *dev, const char *key)
{
  return rec_slot(dev, key)->code;
}

static const char *const k_all_keys[] = {"dram_data_beats", "dram_read_beats", "dram_write_beats",
                                         "pmu_enabled_time", "pmu_running_time"};

/* Every key of rows chan0 .. chan<n - 1> emitted @p code. */
static void assert_all_keys(int n, int code)
{
  char dev[16];
  int i, k;

  for (i = 0; i < n; i++) {
    snprintf(dev, sizeof(dev), "chan%d", i);
    for (k = 0; k < (int)(sizeof(k_all_keys) / sizeof(k_all_keys[0])); k++)
      assert(code_of(dev, k_all_keys[k]) == code);
  }
}

static char g_root[512];
static char g_devs[600];
static char g_cpus[600];

static void tree_init(void)
{
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_devs, sizeof(g_devs), "%s/devices", g_root);
  snprintf(g_cpus, sizeof(g_cpus), "%s/cpu", g_root);
  fake_sysfs_mkdir(g_root, "devices");
  fake_sysfs_mkdir(g_root, "cpu");
  g_info[0] = g_warn[0] = '\0';
  g_n_warn = 0;
}

static void forget_records(void)
{
  int i;

  for (i = 0; i < g_n_rows; i++)
    free(g_rows[i]);
  g_n_rows = 0;
  g_n_recs = 0;
}

static void tree_done(struct x86_uncore_perf *u)
{
  x86_uncore_perf_close(u);
  fake_sysfs_rm(g_root);
  forget_records();
  fake_perf_reset();
}

static void add_file(const char *pmu, const char *sub, const char *content)
{
  char rel[256];

  snprintf(rel, sizeof(rel), "devices/%s/%s", pmu, sub);
  fake_sysfs_write(g_root, rel, content);
}

static void add_cpu(int cpu, int package)
{
  char rel[128], val[16];

  snprintf(rel, sizeof(rel), "cpu/cpu%d/topology/physical_package_id", cpu);
  snprintf(val, sizeof(val), "%d\n", package);
  fake_sysfs_write(g_root, rel, val);
}

/* amd_umc_<n> as on Turin / Genoa: event config:0-7, rdwrmask config:8-9, no umask, no events/. */
static void add_umc(int n, const char *cpumask)
{
  char pmu[32], type[16];

  snprintf(pmu, sizeof(pmu), "amd_umc_%d", n);
  snprintf(type, sizeof(type), "%d\n", UMC_TYPE0 + n);
  add_file(pmu, "type", type);
  add_file(pmu, "cpumask", cpumask);
  add_file(pmu, "format/event", "config:0-7\n");
  add_file(pmu, "format/rdwrmask", "config:8-9\n");
}

/* amd_df with the Zen4 / Zen5 (zen5 != 0) or Zen2 / Zen3 format; @p mux NULL = no interval file. */
static void add_df(int zen5, const char *cpumask, const char *mux)
{
  add_file("amd_df", "type", "11\n");
  add_file("amd_df", "cpumask", cpumask);
  add_file("amd_df", "format/event", zen5 ? "config:0-7,32-37\n" : "config:0-7,32-35,59-60\n");
  add_file("amd_df", "format/umask", zen5 ? "config:8-15,24-27\n" : "config:8-15\n");
  if (mux != NULL)
    add_file("amd_df", "perf_event_mux_interval_ms", mux);
}

static struct x86_uncore_perf make_reader(const struct x86_uncore_profile *p)
{
  struct x86_uncore_perf u = X86_UNCORE_PERF_INIT(p);

  u.devices_dir = g_devs;
  u.cpu_dir = g_cpus;
  u.open_fn = fake_perf_open;
  u.tick_ns = TICK_1MS;
  return u;
}

/* One begin of the family's collector under @p mode; resets the log first. */
static int fit(struct x86_uncore_perf *u, const char *st_name, enum cpu_counter_mode mode,
               const struct x86_uncore_profile *profile, const struct x86_uncore_profile *fallback)
{
  struct stats_type t;

  memset(&t, 0, sizeof(t));
  snprintf(t.st_name, sizeof(t.st_name), "%s", st_name);
  t.st_enabled = 1;
  cpu_counter_mode = mode;
  g_info[0] = g_warn[0] = '\0';
  g_n_warn = 0;
  return amd_uncore_fit(&t, u, 1, profile, fallback);
}

static int fit_milan(struct x86_uncore_perf *u, enum cpu_counter_mode mode)
{
  return fit(u, "amd_x86_uncore_df_milan", mode, &x86_uncore_profile_df_zen3, NULL);
}

static int fit_turin(struct x86_uncore_perf *u, enum cpu_counter_mode mode)
{
  return fit(u, "amd_x86_uncore_df_turin", mode, &x86_uncore_profile_umc,
             &x86_uncore_profile_df_zen5);
}

static void collect(struct x86_uncore_perf *u)
{
  struct stats_type t;

  memset(&t, 0, sizeof(t));
  x86_uncore_perf_collect(&t, u);
}

/* Seeds every open fd, then gives every fd @p v counts in a full-running interval. */
static void two_samples(struct x86_uncore_perf *u, uint64_t v)
{
  int i;

  for (i = 0; i < g_fake_perf_n; i++)
    fake_perf_push(i, 0, 0, 0);
  x86_uncore_perf_read(u);
  for (i = 0; i < g_fake_perf_n; i++)
    fake_perf_push(i, v, 10, 10);
  collect(u);
}

static const enum cpu_counter_mode k_modes[] = {CPU_COUNTER_MODE_REDUCED, CPU_COUNTER_MODE_AUTO,
                                                CPU_COUNTER_MODE_FULL};

static void turin_tree(void)
{
  int n;

  tree_init();
  for (n = 0; n < 24; n++)
    add_umc(n, n < 12 ? "0\n" : "64\n");
  add_df(1, "0,64\n", "1\n");
  add_cpu(0, 0);
  add_cpu(64, 1);
}

static void test_umc_turin_rows(void)
{
  struct x86_uncore_perf u;
  char dev[16];
  int m, n, i;

  for (m = 0; m < 3; m++) {
    turin_tree();
    u = make_reader(&x86_uncore_profile_umc);
    assert(fit_turin(&u, k_modes[m]) == 0 && !u.disabled);
    assert(u.profile == &x86_uncore_profile_umc);
    /* One row per amd_umc_<N>, N the kernel's index; two CAS events on its one cpumask CPU. */
    assert(u.n == 24 && u.n_open == 48 && g_fake_perf_n == 48 && u.packages == 2);
    for (n = 0; n < 24; n++) {
      int cpu = n < 12 ? 0 : 64;

      snprintf(dev, sizeof(dev), "chan%d", n);
      assert(strcmp(u.dev[n].name, dev) == 0 && u.dev[n].n_cpus == 1);
      /* event 0x0a, rdwrmask 1 (read) / 2 (write) at config 8-9; no umask term exists. */
      assert(fake_perf_find(UMC_TYPE0 + n, 0x10a, cpu) >= 0);
      assert(fake_perf_find(UMC_TYPE0 + n, 0x20a, cpu) >= 0);
    }
    for (i = 0; i < g_fake_perf_n; i++)
      assert(g_fake_perf_calls[i].type != DF_TYPE && !g_fake_perf_calls[i].pinned);
    two_samples(&u, 7);
    assert(val_of("chan0", "dram_read_beats") == 7 && val_of("chan23", "dram_write_beats") == 7);
    assert(code_of("chan5", "dram_data_beats") == STATS_SENTINEL_NOT_PRESENT);
    assert(val_of("chan23", "pmu_running_time") == 20);
    assert(code_of("chan24", "dram_read_beats") == -1);
    assert(strstr(g_info, ": fits\n") != NULL && strstr(g_info, "interval") == NULL);
    /* Each UMC names one CPU, but the 24 together name both sockets: no coverage WARN. */
    assert(g_n_warn == 0);
    tree_done(&u);
  }
  printf("PASS umc_turin_rows\n");
}

static void test_umc_genoa_el8_rows(void)
{
  struct x86_uncore_perf u;
  int n;

  tree_init();
  for (n = 0; n < 12; n++)
    add_umc(n, "0\n");
  add_cpu(0, 0);
  add_cpu(1, 1);
  u = make_reader(&x86_uncore_profile_umc);
  assert(fit(&u, "amd_x86_uncore_df_genoa", CPU_COUNTER_MODE_REDUCED, &x86_uncore_profile_umc,
             &x86_uncore_profile_df_zen5) == 0);
  assert(u.n == 12 && u.n_open == 24 && strcmp(u.dev[11].name, "chan11") == 0);
  assert(fake_perf_find(UMC_TYPE0 + 11, 0x20a, 0) >= 0);
  /* el8: every UMC sits on cpumask 0 of a 2-socket node; begin says so once. */
  assert(g_n_warn == 1);
  assert(strstr(g_warn, "amd_umc_<N> cpumask names 1 CPU(s) on a 2-socket node") != NULL);
  tree_done(&u);
  printf("PASS umc_genoa_el8_rows\n");
}

static void test_umc_missing_falls_back_to_df(void)
{
  static const struct {
    enum cpu_counter_mode mode;
    const char *mux;
    int open;
  } cells[] = {{CPU_COUNTER_MODE_REDUCED, "1\n", 0},
               {CPU_COUNTER_MODE_AUTO, "1\n", 0},
               {CPU_COUNTER_MODE_FULL, "1\n", 1},
               {CPU_COUNTER_MODE_AUTO, "10\n", 1}};
  struct x86_uncore_perf u;
  int c;

  for (c = 0; c < 4; c++) {
    tree_init();
    add_df(1, "0,64\n", cells[c].mux);
    add_cpu(0, 0);
    add_cpu(64, 1);
    u = make_reader(&x86_uncore_profile_umc);
    assert(fit_turin(&u, cells[c].mode) == 0);
    /* No amd_umc PMU: the 24-event DF set on 16 counters, under the same gate. */
    assert(u.profile == &x86_uncore_profile_df_zen5 && u.n == 12);
    assert(strstr(g_info, "fallback (no amd_umc PMU), ") != NULL);
    if (cells[c].open) {
      assert(!u.disabled && u.n_open == 48 && g_fake_perf_n == 48);
      assert(strstr(g_info, "fallback (no amd_umc PMU), opened\n") != NULL);
      two_samples(&u, 3);
      assert(val_of("chan11", "dram_read_beats") == 6);
    } else {
      assert(u.disabled && u.n_open == 0 && g_fake_perf_n == 0);
      assert(strstr(g_info, "fallback (no amd_umc PMU), disabled\n") != NULL);
      collect(&u);
      assert_all_keys(12, STATS_SENTINEL_DISABLED);
    }
    tree_done(&u);
  }
  printf("PASS umc_missing_falls_back_to_df\n");
}

static void milan_tree(const char *mux)
{
  tree_init();
  add_df(0, "0\n", mux);
  add_cpu(0, 0);
}

/* Milan: 8 DF events on 4 counters do not fit. */
static void assert_milan_disabled(struct x86_uncore_perf *u)
{
  assert(u->disabled && u->n == 8 && u->n_open == 0 && g_fake_perf_n == 0);
  assert(strstr(g_info, ": disabled\n") != NULL);
  collect(u);
  assert_all_keys(8, STATS_SENTINEL_DISABLED);
}

static void assert_milan_open(struct x86_uncore_perf *u)
{
  assert(!u->disabled && u->n == 8 && u->n_open == 8 && g_fake_perf_n == 8);
  assert(strstr(g_info, ": opened\n") != NULL);
  two_samples(u, 5);
  assert(val_of("chan7", "dram_data_beats") == 5);
  assert(code_of("chan7", "dram_read_beats") == STATS_SENTINEL_NOT_PRESENT);
}

static void test_milan_reduced_disabled(void)
{
  struct x86_uncore_perf u;

  milan_tree("10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  /* reduced never reads the interval: a raised one does not open the set. */
  assert(fit_milan(&u, CPU_COUNTER_MODE_REDUCED) == 0);
  assert_milan_disabled(&u);
  assert(strstr(g_info, "mode reduced: disabled") != NULL && strstr(g_info, "interval") == NULL);
  tree_done(&u);
  printf("PASS milan_reduced_disabled\n");
}

static void test_milan_auto_default_disabled(void)
{
  struct x86_uncore_perf u;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_disabled(&u);
  assert(g_n_warn == 0);
  tree_done(&u);
  printf("PASS milan_auto_default_disabled\n");
}

static void test_milan_auto_raised_open(void)
{
  struct x86_uncore_perf u;

  milan_tree("10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_open(&u);
  tree_done(&u);
  printf("PASS milan_auto_raised_open\n");
}

static void test_milan_full_open(void)
{
  struct x86_uncore_perf u;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_FULL) == 0);
  assert_milan_open(&u);
  assert(strstr(g_info, "interval") == NULL);
  tree_done(&u);
  printf("PASS milan_full_open\n");
}

static void test_milan_auto_core_and_df_independent(void)
{
  struct x86_uncore_perf u;

  /* The site raised only the core PMU's interval: the DF set stays DISABLED. */
  milan_tree("1\n");
  add_file("cpu", "perf_event_mux_interval_ms", "10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_disabled(&u);
  tree_done(&u);
  /* The site raised only the amd_df interval: the DF set opens whatever the core interval is. */
  milan_tree("10\n");
  add_file("cpu", "perf_event_mux_interval_ms", "1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_open(&u);
  tree_done(&u);
  printf("PASS milan_auto_core_and_df_independent\n");
}

static void test_milan_interval_unreadable_disabled(void)
{
  struct x86_uncore_perf u;

  milan_tree(NULL);
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_disabled(&u);
  assert(g_n_warn == 1 && strstr(g_warn, "amd_df/perf_event_mux_interval_ms") != NULL);
  assert(strstr(g_info, "amd_df interval unknown ms, default 1 ms: disabled") != NULL);
  tree_done(&u);
  /* A raised interval with an unknown timer tick is treated as the default too. */
  milan_tree("10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  u.tick_ns = -1;
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_disabled(&u);
  assert(g_n_warn == 1 && strstr(g_info, "default unknown ms: disabled") != NULL);
  tree_done(&u);
  printf("PASS milan_interval_unreadable_disabled\n");
}

static void test_rome_fits_every_mode(void)
{
  struct x86_uncore_perf u;
  int m;

  for (m = 0; m < 3; m++) {
    tree_init();
    add_df(0, "0\n", NULL);
    add_cpu(0, 0);
    u = make_reader(&x86_uncore_profile_df_zen2);
    /* 2 events on 4 counters: open in every mode, the interval is never read (no WARN). */
    assert(fit(&u, "amd_x86_uncore_df_rome", k_modes[m], &x86_uncore_profile_df_zen2, NULL) == 0);
    assert(!u.disabled && u.n == 8 && u.n_open == 2 && g_n_warn == 0);
    assert(strstr(g_info, "; amd_df 2 events per CPU, 4 counters: fits\n") != NULL);
    collect(&u);
    assert(code_of("chan2", "dram_data_beats") == STATS_SENTINEL_NOT_BUILT);
    tree_done(&u);
  }
  printf("PASS rome_fits_every_mode\n");
}

static void test_intel_imc_unchanged(void)
{
  struct x86_uncore_perf u;
  struct stats_type t;

  tree_init();
  add_file("uncore_imc_0", "type", "20\n");
  add_file("uncore_imc_0", "cpumask", "0\n");
  add_file("uncore_imc_0", "format/event", "config:0-7\n");
  add_file("uncore_imc_0", "format/umask", "config:8-15\n");
  add_df(0, "0\n", NULL);
  memset(&t, 0, sizeof(t));
  snprintf(t.st_name, sizeof(t.st_name), "intel_x86_uncore_imc_icx");
  t.st_enabled = 1;
  u = make_reader(&x86_uncore_profile_imc_icx);
  cpu_counter_mode = CPU_COUNTER_MODE_REDUCED;
  assert(x86_uncore_perf_begin(&t, &u, 1) == 0 && !u.disabled);
  /* The begin line, umask placement and opens are as before: no fit gate, no interval read. */
  assert(strcmp(g_info, "intel_x86_uncore_imc_icx: 1 row(s), 2 counter fd(s) open via direct "
                        "perf\n") == 0);
  assert(fake_perf_find(20, 0x0f04, 0) >= 0 && fake_perf_find(20, 0x3004, 0) >= 0);
  assert(g_n_warn == 0 && x86_uncore_profile_imc_icx.n_counters == 0);
  two_samples(&u, 9);
  assert(val_of("mdev0", "dram_cas_reads") == 9);
  tree_done(&u);
  assert(x86_uncore_profile_imc_skx.n_counters == 0 && x86_uncore_profile_imc_spr.n_counters == 0);
  assert(x86_uncore_profile_imc_gnr.n_counters == 0);
  printf("PASS intel_imc_unchanged\n");
}

static void test_begin_verdict_line(void)
{
  struct x86_uncore_perf u;
  struct stats_type t;
  int n;

  milan_tree("10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert(strcmp(g_info, "amd_x86_uncore_df_milan: 8 row(s), 8 counter fd(s) open via direct "
                        "perf; amd_df 8 events per CPU, 4 counters, mode auto, amd_df interval "
                        "10 ms, default 1 ms: opened\n") == 0);
  assert(fit_milan(&u, CPU_COUNTER_MODE_REDUCED) == 0);
  assert(strcmp(g_info,
                "amd_x86_uncore_df_milan: 8 row(s), 0 counter fd(s) open via direct "
                "perf; amd_df 8 events per CPU, 4 counters, mode reduced: disabled\n") == 0);
  tree_done(&u);
  turin_tree();
  u = make_reader(&x86_uncore_profile_umc);
  assert(fit_turin(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert(strcmp(g_info, "amd_x86_uncore_df_turin: 24 row(s), 48 counter fd(s) open via direct "
                        "perf; amd_umc_<N> 2 events per CPU, 4 counters: fits\n") == 0);
  tree_done(&u);
  tree_init();
  add_df(1, "0\n", "1\n");
  for (n = 0; n < 2; n++)
    add_cpu(n, 0);
  u = make_reader(&x86_uncore_profile_umc);
  assert(fit(&u, "amd_x86_uncore_df_genoa", CPU_COUNTER_MODE_FULL, &x86_uncore_profile_umc,
             &x86_uncore_profile_df_zen5) == 0);
  assert(strcmp(g_info, "amd_x86_uncore_df_genoa: 12 row(s), 24 counter fd(s) open via direct "
                        "perf; amd_df 24 events per CPU, 16 counters, mode full: fallback (no "
                        "amd_umc PMU), opened\n") == 0);
  /* Another processor: the type is disabled before any fit decision. */
  memset(&t, 0, sizeof(t));
  snprintf(t.st_name, sizeof(t.st_name), "amd_x86_uncore_df_genoa");
  t.st_enabled = 1;
  g_info[0] = '\0';
  assert(amd_uncore_fit(&t, &u, 0, &x86_uncore_profile_umc, &x86_uncore_profile_df_zen5) == -1);
  assert(!t.st_enabled && u.n == 0 && !u.disabled && u.fit_note[0] == '\0');
  assert(strcmp(g_info, "amd_x86_uncore_df_genoa: disabled (processor does not match)\n") == 0);
  tree_done(&u);
  printf("PASS begin_verdict_line\n");
}

static void test_sighup_redecides(void)
{
  struct x86_uncore_perf u;
  int i;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_disabled(&u);
  /* The site raises the interval; the next SIGHUP (end + begin) opens the set. */
  add_file("amd_df", "perf_event_mux_interval_ms", "10\n");
  collect(&u);
  assert(g_fake_perf_n == 0 && code_of("chan0", "dram_data_beats") == STATS_SENTINEL_DISABLED);
  x86_uncore_perf_end(&u);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_open(&u);
  /* Back to the default: the next begin closes every fd and disables the set again. */
  add_file("amd_df", "perf_event_mux_interval_ms", "1\n");
  x86_uncore_perf_end(&u);
  for (i = 0; i < 8; i++)
    assert(fake_perf_closed(i));
  forget_records();
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert(u.disabled && u.n_open == 0 && g_fake_perf_n == 8);
  collect(&u);
  assert_all_keys(8, STATS_SENTINEL_DISABLED);
  tree_done(&u);
  printf("PASS sighup_redecides\n");
}

int main(void)
{
  test_umc_turin_rows();
  test_umc_genoa_el8_rows();
  test_umc_missing_falls_back_to_df();
  test_milan_reduced_disabled();
  test_milan_auto_default_disabled();
  test_milan_auto_raised_open();
  test_milan_full_open();
  test_milan_auto_core_and_df_independent();
  test_milan_interval_unreadable_disabled();
  test_rome_fits_every_mode();
  test_intel_imc_unchanged();
  test_begin_verdict_line();
  test_sighup_redecides();
  printf("test_x86_uncore_fit passed\n");
  return 0;
}

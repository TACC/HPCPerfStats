/* AMD uncore fit gate (amd_uncore_fit) on a fake sysfs tree with pipe-backed perf fds and fake
 * perf groups: Genoa / Turin rows from the amd_umc_<N> PMUs, the amd_df Zen4 / Zen5 fallback
 * self-rotated in 2 groups with each channel's read and write together, every cpu_counter_mode
 * cell of Rome and Milan (reduced always rotates a set that does not fit; full and auto open it
 * whole only at a raised amd_df interval, which both read), rotated-out rows ROTATED_OUT on every
 * key, schema option G, Intel IMC unchanged, the begin verdict line and a SIGHUP re-decision. The
 * stats and schema setters and the log are recorded here; each case prints one "PASS <case>"
 * line. */
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "amd_x86_uncore_df.h"
#include "cpu_counter_mode.h"
#include "monitor_log.h"
#include "schema.h"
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

/* Recording schema setter: the last G per key (0 = cleared). */
#define MAX_G_KEYS 16
static char g_g_keys[MAX_G_KEYS][32];
static unsigned int g_g_vals[MAX_G_KEYS];
static int g_n_g;

int schema_set_rotation_groups(struct schema *sc, const char *key, unsigned int g)
{
  int i;

  assert(sc != NULL && key != NULL);
  for (i = 0; i < g_n_g && strcmp(g_g_keys[i], key) != 0; i++)
    ;
  if (i == g_n_g) {
    assert(g_n_g < MAX_G_KEYS);
    snprintf(g_g_keys[g_n_g++], sizeof(g_g_keys[0]), "%s", key);
  }
  g_g_vals[i] = g > 1 ? g : 0;
  return 0;
}

/* Last G recorded for @p key, -1 when never set. */
static int g_of(const char *key)
{
  int i;

  for (i = 0; i < g_n_g; i++)
    if (strcmp(g_g_keys[i], key) == 0)
      return (int)g_g_vals[i];
  return -1;
}

static char g_root[512];
static char g_devs[600];
static char g_cpus[600];

/* Cumulative {value, enabled, running} per fake fd and the fake clock. */
static uint64_t g_cum[FAKE_PERF_MAX][3];
static uint64_t g_now;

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
  memset(g_cum, 0, sizeof(g_cum));
  g_now = 0;
  fake_clock_set(0);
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
  u.rotate_hooks.open = fake_perf_open_group;
  u.rotate_hooks.ioctl = fake_perf_ioctl;
  u.rotate_hooks.now_ns = fake_clock_ns;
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
  g_n_g = 0;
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

/* One collect on a rotated reader: the clock advances 10 ns; the leader of each enabled group
 * gets one PERF_FORMAT_GROUP record (10 ns enabled and running, every member +@p v). */
static void push_all(uint64_t v)
{
  int i, j;

  g_now += 10;
  fake_clock_set(g_now);
  for (i = 0; i < g_fake_perf_n; i++) {
    const struct fake_perf_call *c = &g_fake_perf_calls[i];
    uint64_t vals[FAKE_PERF_MAX];
    uint64_t nr = 0;

    if (fake_perf_closed(i) || c->group_fd >= 0 || !(c->read_format & PERF_FORMAT_GROUP) ||
        !c->enabled)
      continue;
    g_cum[i][1] += 10;
    g_cum[i][2] += 10;
    for (j = i; j < g_fake_perf_n; j++) {
      if (j != i && g_fake_perf_calls[j].group_fd != c->rfd)
        continue;
      g_cum[j][0] += v;
      vals[nr++] = g_cum[j][0];
    }
    fake_perf_push_group(i, nr, g_cum[i][1], g_cum[i][2], vals);
  }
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
    assert(fit_turin(&u, k_modes[m]) == 0 && !u.rotate && u.n_rot == 0);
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
    assert(g_of("dram_read_beats") == 0 && g_of("pmu_running_time") == 0);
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

/* Every rotated PMU instance's fds are grouped; group 0 counts, one group per CPU at a time. */
static void assert_grouped(int n_fds)
{
  int i;

  assert(g_fake_perf_n == n_fds);
  for (i = 0; i < g_fake_perf_n; i++) {
    assert(g_fake_perf_calls[i].read_format & PERF_FORMAT_GROUP);
    assert(!g_fake_perf_calls[i].pinned && g_fake_perf_calls[i].disabled);
  }
  assert(fake_perf_groups_enabled(0) == 1);
}

static void milan_tree(const char *mux)
{
  tree_init();
  add_df(0, "0\n", mux);
  add_cpu(0, 0);
}

/* Milan rotated: 8 rows, 8 grouped fds in 2 groups of 4, G=2 on the beat and time keys. */
static void assert_milan_rotated(struct x86_uncore_perf *u)
{
  assert(u->rotate && u->n == 8 && u->n_open == 8 && u->groups == 2 && u->n_rot == 1);
  assert_grouped(8);
  assert(strstr(g_info, ": rotated 2\n") != NULL);
  assert(g_of("dram_data_beats") == 2 && g_of("pmu_enabled_time") == 2);
  assert(g_of("pmu_running_time") == 2 && g_of("dram_read_beats") == 0);
}

/* Milan opened whole: 8 ungrouped fds, the kernel multiplexes; no key carries G. */
static void assert_milan_open(struct x86_uncore_perf *u)
{
  int i;

  assert(!u->rotate && u->n == 8 && u->n_open == 8 && g_fake_perf_n == 8 && u->n_rot == 0);
  for (i = 0; i < g_fake_perf_n; i++)
    assert(!(g_fake_perf_calls[i].read_format & PERF_FORMAT_GROUP));
  assert(strstr(g_info, ": opened\n") != NULL);
  assert(g_of("dram_data_beats") == 0 && g_of("pmu_running_time") == 0);
  two_samples(u, 5);
  assert(val_of("chan7", "dram_data_beats") == 5);
  assert(code_of("chan7", "dram_read_beats") == STATS_SENTINEL_NOT_PRESENT);
}

/* Rows chan<first> .. chan<last> counted this collect (beats == @p v), the others rotated out on
 * every key. */
static void assert_milan_collect(int active_first, uint64_t v)
{
  char dev[16];
  int i;

  for (i = 0; i < 8; i++) {
    snprintf(dev, sizeof(dev), "chan%d", i);
    if (i >= active_first && i < active_first + 4) {
      assert(val_of(dev, "dram_data_beats") == v);
      assert(code_of(dev, "pmu_enabled_time") == 0);
    } else {
      assert(code_of(dev, "dram_data_beats") == STATS_SENTINEL_ROTATED_OUT);
      assert(code_of(dev, "pmu_enabled_time") == STATS_SENTINEL_ROTATED_OUT);
      assert(code_of(dev, "pmu_running_time") == STATS_SENTINEL_ROTATED_OUT);
    }
    assert(code_of(dev, "dram_read_beats") == STATS_SENTINEL_NOT_PRESENT);
  }
}

static void test_milan_reduced_rotated_g2(void)
{
  struct x86_uncore_perf u;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_REDUCED) == 0);
  assert_milan_rotated(&u);
  assert(strstr(g_info, "mode reduced: rotated 2") != NULL && strstr(g_info, "interval") == NULL);
  push_all(5);
  collect(&u);
  assert_milan_collect(0, 5);
  tree_done(&u);
  printf("PASS milan_reduced_rotated_g2\n");
}

static void test_milan_auto_default_rotated(void)
{
  struct x86_uncore_perf u;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_rotated(&u);
  assert(strstr(g_info, "mode auto, amd_df interval 1 ms, default 1 ms: rotated 2") != NULL);
  assert(g_n_warn == 0);
  tree_done(&u);
  printf("PASS milan_auto_default_rotated\n");
}

/* reduced never reads the interval: a raised one still rotates the set. */
static void test_milan_reduced_raised_still_rotates(void)
{
  struct x86_uncore_perf u;

  milan_tree("10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_REDUCED) == 0);
  assert_milan_rotated(&u);
  assert(strstr(g_info, "interval") == NULL);
  tree_done(&u);
  printf("PASS milan_reduced_raised_still_rotates\n");
}

/* full (and auto resolved to full) at a raised amd_df interval opens the whole set. */
static void test_milan_full_raised_opens(void)
{
  static const enum cpu_counter_mode modes[] = {CPU_COUNTER_MODE_FULL, CPU_COUNTER_MODE_AUTO};
  struct x86_uncore_perf u;
  int m;

  for (m = 0; m < 2; m++) {
    milan_tree("10\n");
    u = make_reader(&x86_uncore_profile_df_zen3);
    assert(fit_milan(&u, modes[m]) == 0);
    assert_milan_open(&u);
    assert(strstr(g_info, "amd_df interval 10 ms, default 1 ms: opened") != NULL);
    tree_done(&u);
  }
  printf("PASS milan_full_raised_opens\n");
}

/* Explicit full reads the amd_df interval: at the default it self-rotates. */
static void test_milan_full_default_rotates(void)
{
  struct x86_uncore_perf u;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_FULL) == 0);
  assert_milan_rotated(&u);
  assert(strstr(g_info, "mode full, amd_df interval 1 ms, default 1 ms: rotated 2") != NULL);
  tree_done(&u);
  printf("PASS milan_full_default_rotates\n");
}

/* A rotated-out row publishes ROTATED_OUT on every key, the pmu_*_time keys included; the next
 * collect counts the other group, whose first read is scaled by the wall time since open, so its
 * lifetime covers the collect it was rotated out. */
static void test_rotated_rows_pmu_times_rotated_out(void)
{
  struct x86_uncore_perf u;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_REDUCED) == 0);
  push_all(7);
  collect(&u);
  assert_milan_collect(0, 7);
  assert(val_of("chan0", "pmu_enabled_time") == 10 && val_of("chan0", "pmu_running_time") == 10);
  assert(fake_perf_groups_enabled(0) == 1);
  push_all(7);
  collect(&u);
  assert_milan_collect(4, 14); /* 7 x (20 - 0) / 10 */
  assert(val_of("chan4", "pmu_enabled_time") == 10);
  assert(code_of("chan0", "pmu_running_time") == STATS_SENTINEL_ROTATED_OUT);
  push_all(7);
  collect(&u);
  assert_milan_collect(0, 21); /* 7 + 7 x (30 - 10) / 10 */
  tree_done(&u);
  printf("PASS rotated_rows_pmu_times_rotated_out\n");
}

/* Genoa / Turin without amd_umc: the 24-event DF set on 16 counters rotates in 2 groups with each
 * channel's read and write in one group (reduced, auto and full at the default interval), and
 * opens whole at a raised interval in auto. */
static void test_df_fallback_rotated_g2_rw_cogrouped(void)
{
  static const struct {
    enum cpu_counter_mode mode;
    const char *mux;
    int open;
  } cells[] = {{CPU_COUNTER_MODE_REDUCED, "1\n", 0},
               {CPU_COUNTER_MODE_AUTO, "1\n", 0},
               {CPU_COUNTER_MODE_FULL, "1\n", 0},
               {CPU_COUNTER_MODE_AUTO, "10\n", 1}};
  struct x86_uncore_perf u;
  char dev[16];
  int c, i, t;

  for (c = 0; c < 4; c++) {
    tree_init();
    add_df(1, "0,64\n", cells[c].mux);
    add_cpu(0, 0);
    add_cpu(64, 1);
    u = make_reader(&x86_uncore_profile_umc);
    assert(fit_turin(&u, cells[c].mode) == 0);
    assert(u.profile == &x86_uncore_profile_df_zen5 && u.n == 12 && u.n_open == 48);
    if (cells[c].open) {
      assert(!u.rotate && g_fake_perf_n == 48);
      assert(strstr(g_info, "fallback (no amd_umc PMU), opened\n") != NULL);
      two_samples(&u, 3);
      assert(val_of("chan11", "dram_read_beats") == 6);
      tree_done(&u);
      continue;
    }
    assert(u.rotate && u.groups == 2 && g_fake_perf_n == 48);
    assert(strstr(g_info, "fallback (no amd_umc PMU), rotated 2\n") != NULL);
    assert(fake_perf_groups_enabled(0) == 1 && fake_perf_groups_enabled(64) == 1);
    assert(g_of("dram_read_beats") == 2 && g_of("dram_write_beats") == 2);
    assert(g_of("dram_data_beats") == 0);
    for (t = 0; t < 2; t++) {
      push_all(3);
      collect(&u);
      for (i = 0; i < 12; i++) {
        int counted = (i < 8) == (t == 0);

        snprintf(dev, sizeof(dev), "chan%d", i);
        /* read and write of a channel count, or rotate out, together (both sockets summed) */
        if (counted) {
          assert(code_of(dev, "dram_read_beats") == 0 && code_of(dev, "dram_write_beats") == 0);
          assert(val_of(dev, "dram_read_beats") == (t == 0 ? 6 : 12));
        } else {
          assert(code_of(dev, "dram_read_beats") == STATS_SENTINEL_ROTATED_OUT);
          assert(code_of(dev, "dram_write_beats") == STATS_SENTINEL_ROTATED_OUT);
        }
      }
    }
    tree_done(&u);
  }
  printf("PASS df_fallback_rotated_g2_rw_cogrouped\n");
}

/* The site raised only the core PMU's interval: the DF set still rotates; only the amd_df
 * interval opens it. */
static void test_milan_auto_core_and_df_independent(void)
{
  struct x86_uncore_perf u;

  milan_tree("1\n");
  add_file("cpu", "perf_event_mux_interval_ms", "10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_rotated(&u);
  tree_done(&u);
  milan_tree("10\n");
  add_file("cpu", "perf_event_mux_interval_ms", "1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_open(&u);
  tree_done(&u);
  printf("PASS milan_auto_core_and_df_independent\n");
}

/* An unreadable interval or tick counts as the default (one WARN): the set rotates. */
static void test_milan_interval_unreadable_rotated(void)
{
  struct x86_uncore_perf u;

  milan_tree(NULL);
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_FULL) == 0);
  assert_milan_rotated(&u);
  assert(g_n_warn == 1 && strstr(g_warn, "amd_df/perf_event_mux_interval_ms") != NULL);
  assert(strstr(g_info, "amd_df interval unknown ms, default 1 ms: rotated 2") != NULL);
  tree_done(&u);
  milan_tree("10\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  u.tick_ns = -1;
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_rotated(&u);
  assert(g_n_warn == 1 && strstr(g_info, "default unknown ms: rotated 2") != NULL);
  tree_done(&u);
  printf("PASS milan_interval_unreadable_rotated\n");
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
    assert(!u.rotate && u.n == 8 && u.n_open == 2 && g_n_warn == 0);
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
  assert(x86_uncore_perf_begin(&t, &u, 1) == 0 && !u.rotate);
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
  x86_uncore_perf_end(&u);
  fake_perf_reset();
  assert(fit_milan(&u, CPU_COUNTER_MODE_REDUCED) == 0);
  assert(strcmp(g_info,
                "amd_x86_uncore_df_milan: 8 row(s), 8 counter fd(s) open via direct "
                "perf; amd_df 8 events per CPU, 4 counters, mode reduced: rotated 2\n") == 0);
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
                        "perf; amd_df 24 events per CPU, 16 counters, mode full, amd_df interval "
                        "1 ms, default 1 ms: fallback (no amd_umc PMU), rotated 2\n") == 0);
  /* Another processor: the type is disabled before any fit decision. */
  memset(&t, 0, sizeof(t));
  snprintf(t.st_name, sizeof(t.st_name), "amd_x86_uncore_df_genoa");
  t.st_enabled = 1;
  g_info[0] = '\0';
  assert(amd_uncore_fit(&t, &u, 0, &x86_uncore_profile_umc, &x86_uncore_profile_df_zen5) == -1);
  assert(!t.st_enabled && u.n == 0 && !u.rotate && u.fit_note[0] == '\0');
  assert(strcmp(g_info, "amd_x86_uncore_df_genoa: disabled (processor does not match)\n") == 0);
  tree_done(&u);
  printf("PASS begin_verdict_line\n");
}

static void test_sighup_redecides(void)
{
  struct x86_uncore_perf u;
  int i, n;

  milan_tree("1\n");
  u = make_reader(&x86_uncore_profile_df_zen3);
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_rotated(&u);
  /* The site raises the interval; the next SIGHUP (end + begin) opens the set whole. */
  add_file("amd_df", "perf_event_mux_interval_ms", "10\n");
  x86_uncore_perf_end(&u);
  for (i = 0; i < 8; i++)
    assert(fake_perf_closed(i));
  fake_perf_reset();
  forget_records();
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert_milan_open(&u);
  /* Back to the default: the next begin closes every fd and rotates the set again. */
  add_file("amd_df", "perf_event_mux_interval_ms", "1\n");
  x86_uncore_perf_end(&u);
  n = g_fake_perf_n;
  for (i = 0; i < n; i++)
    assert(fake_perf_closed(i));
  forget_records();
  assert(fit_milan(&u, CPU_COUNTER_MODE_AUTO) == 0);
  assert(u.rotate && u.groups == 2 && g_fake_perf_n == n + 8);
  /* Lifetimes survive the re-begin by row name: chan0 keeps its 5 and counts on. */
  push_all(4);
  collect(&u);
  assert(val_of("chan0", "dram_data_beats") == 9);
  tree_done(&u);
  printf("PASS sighup_redecides\n");
}

int main(void)
{
  test_umc_turin_rows();
  test_umc_genoa_el8_rows();
  test_milan_reduced_rotated_g2();
  test_milan_auto_default_rotated();
  test_milan_reduced_raised_still_rotates();
  test_milan_full_raised_opens();
  test_milan_full_default_rotates();
  test_rotated_rows_pmu_times_rotated_out();
  test_df_fallback_rotated_g2_rw_cogrouped();
  test_milan_auto_core_and_df_independent();
  test_milan_interval_unreadable_rotated();
  test_rome_fits_every_mode();
  test_intel_imc_unchanged();
  test_begin_verdict_line();
  test_sighup_redecides();
  printf("test_x86_uncore_fit passed\n");
  return 0;
}

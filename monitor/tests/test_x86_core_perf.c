/* x86_core_perf: per-class and per-mode event resolution, auto mode resolution, the always-on set
 * and the self-rotation groups of every Intel / AMD row (plan Group C table), the begin verdict
 * line, per-CPU opens through the rotator (never pinned), sentinel codes (never DISABLED; rotated
 * out = ROTATED_OUT), scaled and wall-scaled lifetimes, D6 sharing sums and the contention feed,
 * driven through the fake sysfs tree, fake perf groups and the fake clock. Every test injects the
 * NMI watchdog file, the mux interval file and the timer tick, so no host value is read. The
 * outside-holder budget: shrink and reopen on ENTER, stay while the holder scan (fake /proc in the
 * devices dir) finds a holder, restore (reduced), no re-plan on overflow or in any full. Each
 * named case prints one "PASS <case>" line. */
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "monitor_log.h"
#include "monitor_release_log.h"
#include "perf_util_rotate.h"
#include "stats_text_format.h"
#include "test_fake_perf.h"
#include "x86_core_perf.h"

#define CPU_TYPE 4
#define SCALED_FORMAT (PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING)
#define GROUP_FORMAT (SCALED_FORMAT | PERF_FORMAT_GROUP)
#define INTEL_FULL_EVENTS 11    /* 3 architectural + 8 per-width FP_ARITH */
#define INTEL_REDUCED_EVENTS 14 /* + the combined umasks 0x03, 0x18, 0x60 */
#define TICK_1MS 1000000LL
#define V_PREFIX "x86_core_perf: cpu_counter_mode="
#define V12_NEEDLE "general counters per CPU (row expects"
#define G_PREFIX "x86_core_perf: always on:"
#define TICK_NS 1000ULL

static char g_root[512];
static char g_dev[600];
static char g_wd[600];

static struct x86_core_perf_cfg cfg_mode(enum cpu_counter_mode mode)
{
  struct x86_core_perf_cfg c;

  memset(&c, 0, sizeof(c));
  c.devices_dir = g_dev;
  c.hooks.open = fake_perf_open_group;
  c.hooks.ioctl = fake_perf_ioctl;
  c.hooks.now_ns = fake_clock_ns;
  c.mode = mode;
  c.nmi_watchdog_path = g_wd;
  c.tick_ns = TICK_1MS;
  c.contention.proc_root = g_dev; /* holder scan on the fake tree, never the host /proc */
  return c;
}

static struct x86_core_perf_cfg cfg(void)
{
  return cfg_mode(CPU_COUNTER_MODE_FULL);
}

static void fresh_root(void)
{
  fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_dev, sizeof(g_dev), "%s/devices", g_root);
  snprintf(g_wd, sizeof(g_wd), "%s/nmi_watchdog", g_root);
}

/* The x86 `cpu` PMU as the kernel exposes it: generic aliases only, no model events; stock mux
 * interval (1 ms) and the NMI watchdog off unless a test says otherwise. */
static void make_tree(int amd, int with_ref_cycles)
{
  fresh_root();
  fake_sysfs_write(g_root, "devices/cpu/type", "4\n");
  fake_sysfs_write(g_root, "devices/cpu/format/event", "config:0-7,32-35\n");
  fake_sysfs_write(g_root, "devices/cpu/format/umask", "config:8-15\n");
  fake_sysfs_write(g_root, "devices/cpu/events/instructions", "event=0xc0\n");
  fake_sysfs_write(g_root, "devices/cpu/events/cpu-cycles", amd ? "event=0x76\n" : "event=0x3c\n");
  if (with_ref_cycles)
    fake_sysfs_write(g_root, "devices/cpu/events/ref-cycles", "event=0x00,umask=0x03\n");
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "1\n");
  fake_sysfs_write(g_root, "devices/msr/type", "9\n");
  fake_sysfs_write(g_root, "nmi_watchdog", "0\n");
}

/* Watchdog file content, or NULL to remove the file. */
static void set_watchdog(const char *content)
{
  if (content != NULL)
    fake_sysfs_write(g_root, "nmi_watchdog", content);
  else
    unlink(g_wd);
}

static void assert_counting_attr(const struct perf_event_attr *a, uint32_t type, uint64_t config)
{
  assert(a->type == type);
  assert(a->config == config);
  assert(a->pinned == 0 && a->exclusive == 0);
}

/* Points stdout / stderr (the warn sinks) and the info stream at @p f; saves the old fds. */
static void capture_logs(FILE *f, int saved[2])
{
  fflush(stdout);
  fflush(stderr);
  saved[0] = dup(1);
  saved[1] = dup(2);
  assert(saved[0] >= 0 && saved[1] >= 0);
  assert(dup2(fileno(f), 1) == 1 && dup2(fileno(f), 2) == 2);
  monitor_log_set_stream(f);
}

static void release_logs(FILE *f, const int saved[2])
{
  fflush(stdout);
  fflush(stderr);
  fflush(f);
  assert(dup2(saved[0], 1) == 1 && dup2(saved[1], 2) == 2);
  close(saved[0]);
  close(saved[1]);
  monitor_log_set_stream(NULL);
}

/* Lines of @p f containing @p needle; the last one (newline stripped) goes to @p last. */
static int count_lines(FILE *f, const char *needle, char *last, size_t cap)
{
  char line[1024];
  int n = 0;

  rewind(f);
  if (last != NULL)
    last[0] = '\0';
  while (fgets(line, sizeof(line), f) != NULL) {
    if (strstr(line, needle) == NULL)
      continue;
    n++;
    if (last != NULL) {
      line[strcspn(line, "\n")] = '\0';
      snprintf(last, cap, "%s", line);
    }
  }
  return n;
}

/* Cumulative {value, enabled, running} per fake fd and the fake clock, advanced one collect at a
 * time by push_collect. */
static uint64_t g_cum[FAKE_PERF_MAX][3];
static uint64_t g_now;

static void reset_fakes(void)
{
  fake_perf_reset();
  memset(g_cum, 0, sizeof(g_cum));
  g_now = 0;
  fake_clock_set(0);
}

/* Configs that run the whole enabled time (fixed counters). */
static const uint64_t *g_fixed;
static int g_nfixed;

static uint64_t run_of(const struct fake_perf_call *c, uint64_t enabled, uint64_t gen_run,
                       uint64_t unscheduled)
{
  int k;

  if (unscheduled != 0 && c->config == unscheduled)
    return 0;
  for (k = 0; k < g_nfixed; k++)
    if (c->config == g_fixed[k])
      return enabled;
  return gen_run;
}

/* One collect's samples on every open fd: an ungrouped fd gains @p value counts and @p enabled
 * ns, running @p gen_run ns (configs in g_fixed run all of it, @p unscheduled none); the leader of
 * each enabled group gets one PERF_FORMAT_GROUP record, every member +@p value. The fake clock
 * advances by @p enabled first. */
static void push_collect(uint64_t value, uint64_t enabled, uint64_t gen_run, uint64_t unscheduled)
{
  int i, j;

  g_now += enabled;
  fake_clock_set(g_now);
  for (i = 0; i < g_fake_perf_n; i++) {
    const struct fake_perf_call *c = &g_fake_perf_calls[i];
    uint64_t vals[FAKE_PERF_MAX];
    uint64_t nr = 0;

    if (fake_perf_closed(i) || c->group_fd >= 0)
      continue;
    if (!(c->read_format & PERF_FORMAT_GROUP)) {
      g_cum[i][0] += value;
      g_cum[i][1] += enabled;
      g_cum[i][2] += run_of(c, enabled, gen_run, unscheduled);
      fake_perf_push(i, g_cum[i][0], g_cum[i][1], g_cum[i][2]);
      continue;
    }
    if (!c->enabled)
      continue;
    g_cum[i][1] += enabled;
    g_cum[i][2] += run_of(c, enabled, gen_run, unscheduled);
    for (j = i; j < g_fake_perf_n; j++) {
      if (j != i && g_fake_perf_calls[j].group_fd != c->rfd)
        continue;
      g_cum[j][0] += value;
      vals[nr++] = g_cum[j][0];
    }
    fake_perf_push_group(i, nr, g_cum[i][1], g_cum[i][2], vals);
  }
}

/* One collect of CPUs 0..ncpus-1 into @p m (the last CPU's counts) and the rotation step. */
static void collect_all(int ncpus, struct x86_core_counts *m)
{
  int cpu;

  for (cpu = 0; cpu < ncpus; cpu++)
    x86_core_perf_collect_cpu(cpu, m);
  perf_rotate_step(perf_rotate_core());
}

/* Begins @p proc on @p ncpus CPUs with watchdog @p wd and @p gp_counters; the verdict line goes to
 * @p line (when not NULL), the group line to @p groups (when not NULL), the low-counter WARN count
 * is returned (DEBUG builds; 0 otherwise). */
static int begin_logged(int ncpus, processor_t proc, const struct x86_core_perf_cfg *c, char *line,
                        char *groups, size_t cap)
{
  FILE *f = tmpfile();
  int saved[2], warns;

  assert(f != NULL);
  capture_logs(f, saved);
  assert(x86_core_perf_begin(ncpus, proc, c) == 0);
  release_logs(f, saved);
  assert(count_lines(f, V_PREFIX, line, cap) == 1); /* one verdict line per begin */
  if (groups != NULL)
    count_lines(f, G_PREFIX, groups, cap);
  warns = count_lines(f, V12_NEEDLE, NULL, 0);
  fclose(f);
#ifdef DEBUG
  return warns;
#else
  (void)warns;
  return 0;
#endif
}

/* Begins class @p proc on one CPU (fresh tree) and returns the plan; @p line gets the verdict. */
static struct x86_core_plan plan_of(processor_t proc, int amd, enum cpu_counter_mode mode,
                                    const char *wd, unsigned int gp_counters, char *line,
                                    size_t cap)
{
  struct x86_core_perf_cfg c = cfg_mode(mode);
  struct x86_core_plan p;

  make_tree(amd, !amd);
  set_watchdog(wd);
  reset_fakes();
  c.gp_counters = gp_counters;
  (void)begin_logged(1, proc, &c, line, NULL, cap);
  x86_core_perf_plan(&p);
  return p;
}

static void assert_line(const char *got, const char *want)
{
  if (strcmp(got, want) != 0) {
    fprintf(stderr, "line\n  got:  %s\n  want: %s\n", got, want);
    assert(0);
  }
}

/* Every rotated group of @p p uses at most @p cap general slots beside the always-on ones, given
 * the per-event slot costs @p slots; every group 0..G-1 has a member. */
static void assert_groups_fit(const struct x86_core_plan *p, const unsigned int *slots,
                              unsigned int free)
{
  unsigned int ao = 0;
  int k, e;

  for (e = 0; e < X86_CORE_NEVENTS; e++)
    if (p->group[e] == PERF_ROTATE_ALWAYS_ON)
      ao += slots[e];
  assert(ao <= free);
  for (k = 0; k < p->groups; k++) {
    unsigned int used = 0;
    int members = 0;

    for (e = 0; e < X86_CORE_NEVENTS; e++)
      if (p->group[e] == k) {
        used += slots[e];
        members++;
      }
    assert(members > 0 && ao + used <= free);
  }
}

/* Intel slot costs with the watchdog on (cycles on a general counter) or off. */
static void intel_slots(unsigned int *slots, int wd_on)
{
  int e;

  memset(slots, 0, sizeof(unsigned int) * X86_CORE_NEVENTS);
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_8_FLOPS; e++)
    slots[e] = 1;
  slots[X86_CORE_CYCLES] = wd_on ? 1 : 0;
}

static const int g_intel_reduced_total[] = {X86_CORE_FP_128B_DOUBLE, X86_CORE_FP_512B_SINGLE,
                                            X86_CORE_FP_1_FLOP, X86_CORE_FP_4_FLOPS,
                                            X86_CORE_FP_8_FLOPS};
#define N_REDUCED_TOTAL (sizeof(g_intel_reduced_total) / sizeof(g_intel_reduced_total[0]))

static int is_reduced_total(int e)
{
  size_t k;

  for (k = 0; k < N_REDUCED_TOTAL; k++)
    if (g_intel_reduced_total[k] == e)
      return 1;
  return 0;
}

static void test_resolve_intel_server_rows(void)
{
  static const processor_t classes[] = {SKYLAKE_X,       CASCADE_LAKE,   ICELAKE_SERVER,
                                        SAPPHIRE_RAPIDS, EMERALD_RAPIDS, GRANITE_RAPIDS};
  static const uint64_t fp[8] = {0x01c7, 0x02c7, 0x04c7, 0x08c7, 0x10c7, 0x20c7, 0x40c7, 0x80c7};
  struct x86_core_perf_cfg c;
  struct perf_event_attr a[X86_CORE_NEVENTS];
  int ok[X86_CORE_NEVENTS];
  size_t k;
  int e;

  make_tree(0, 1);
  for (k = 0; k < sizeof(classes) / sizeof(classes[0]); k++) {
    /* full: 3 fixed events and the 8 per-width umasks; the combined umasks feed no key there. */
    c = cfg();
    assert(x86_core_perf_resolve(classes[k], &c, a, ok) == INTEL_FULL_EVENTS);
    assert_counting_attr(&a[X86_CORE_INSTRUCTIONS], CPU_TYPE, 0xc0);
    assert_counting_attr(&a[X86_CORE_CYCLES], CPU_TYPE, 0x3c);
    assert_counting_attr(&a[X86_CORE_REF_CYCLES], CPU_TYPE, 0x0300);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++) {
      assert(ok[e] == X86_CORE_EV_OPEN);
      assert_counting_attr(&a[e], CPU_TYPE, fp[e - X86_CORE_FP_SCALAR_DOUBLE]);
    }
    assert(ok[X86_CORE_FP_1_FLOP] == X86_CORE_EV_UNUSED);
    assert(ok[X86_CORE_FP_4_FLOPS] == X86_CORE_EV_UNUSED);
    assert(ok[X86_CORE_FP_8_FLOPS] == X86_CORE_EV_UNUSED);
    for (e = X86_CORE_AMD_RET_INSTR; e < X86_CORE_NEVENTS; e++)
      assert(ok[e] == X86_CORE_EV_ABSENT);

    /* reduced: every per-width umask (each feeds its key) plus the combined ones it sums. */
    c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
    assert(x86_core_perf_resolve(classes[k], &c, a, ok) == INTEL_REDUCED_EVENTS);
    assert_counting_attr(&a[X86_CORE_FP_1_FLOP], CPU_TYPE, 0x03c7);
    assert_counting_attr(&a[X86_CORE_FP_4_FLOPS], CPU_TYPE, 0x18c7);
    assert_counting_attr(&a[X86_CORE_FP_8_FLOPS], CPU_TYPE, 0x60c7);
    for (e = X86_CORE_INSTRUCTIONS; e <= X86_CORE_FP_8_FLOPS; e++)
      assert(ok[e] == X86_CORE_EV_OPEN);
  }
}

static void test_resolve_amd_rows(void)
{
  struct x86_core_perf_cfg c;
  struct perf_event_attr a[X86_CORE_NEVENTS];
  int ok[X86_CORE_NEVENTS];
  int e, mode;

  /* Turin: the kernel names ref-cycles, but no AMD class reads it; the DP pair in every mode. */
  make_tree(1, 1);
  for (mode = CPU_COUNTER_MODE_REDUCED; mode <= CPU_COUNTER_MODE_FULL; mode++) {
    c = cfg_mode((enum cpu_counter_mode)mode);
    assert(x86_core_perf_resolve(AMD_TURIN, &c, a, ok) == 6);
    assert(ok[X86_CORE_REF_CYCLES] == X86_CORE_EV_ABSENT);
    assert_counting_attr(&a[X86_CORE_INSTRUCTIONS], CPU_TYPE, 0xc0);
    assert_counting_attr(&a[X86_CORE_CYCLES], CPU_TYPE, 0x76);
    assert_counting_attr(&a[X86_CORE_AMD_RET_INSTR], CPU_TYPE, 0xc0);
    assert_counting_attr(&a[X86_CORE_AMD_FLOPS], CPU_TYPE, 0x0f03);
    assert_counting_attr(&a[X86_CORE_AMD_FLOPS_DP_PD], CPU_TYPE, 0xaf03);
    assert_counting_attr(&a[X86_CORE_AMD_FLOPS_DP_SD], CPU_TYPE, 0x8f03);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_8_FLOPS; e++)
      assert(ok[e] == X86_CORE_EV_ABSENT);
  }
  /* Milan / Genoa: total FLOPs with umask 0xff, no precision split; reduced = full. */
  make_tree(1, 0);
  for (mode = CPU_COUNTER_MODE_REDUCED; mode <= CPU_COUNTER_MODE_FULL; mode++) {
    c = cfg_mode((enum cpu_counter_mode)mode);
    assert(x86_core_perf_resolve(AMD_MILAN, &c, a, ok) == 4);
    assert_counting_attr(&a[X86_CORE_AMD_FLOPS], CPU_TYPE, 0xff03);
    assert(ok[X86_CORE_AMD_FLOPS_DP_PD] == X86_CORE_EV_ABSENT);
    assert(ok[X86_CORE_REF_CYCLES] == X86_CORE_EV_ABSENT);
    assert(x86_core_perf_resolve(AMD_GENOA, &c, a, ok) == 4);
  }
}

static void test_resolve_generic_only_classes(void)
{
  /* No row: generic events plus ref-cycles, unknown included (it is not an AMD class). */
  static const processor_t intel_like[] = {SKYLAKE, SIERRA_FOREST,   WESTMERE,
                                           NEHALEM, (processor_t)77, PROCESSOR_UNKNOWN};
  struct x86_core_perf_cfg c;
  struct perf_event_attr a[X86_CORE_NEVENTS];
  int ok[X86_CORE_NEVENTS];
  size_t k;
  int e;

  make_tree(0, 1);
  c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  for (k = 0; k < sizeof(intel_like) / sizeof(intel_like[0]); k++) {
    assert(x86_core_perf_resolve(intel_like[k], &c, a, ok) == 3);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e < X86_CORE_NEVENTS; e++)
      assert(ok[e] == X86_CORE_EV_ABSENT);
  }
  make_tree(1, 1);
  assert(x86_core_perf_resolve(AMD_ROME, &c, a, ok) == 2); /* AMD: no ref-cycles */
  assert(ok[X86_CORE_INSTRUCTIONS] && ok[X86_CORE_CYCLES] && !ok[X86_CORE_REF_CYCLES]);
}

/* sysfs names win; an architectural event the kernel does not name (or names unparsably)
 * falls back to PERF_TYPE_HARDWARE; no cpu PMU: -1. */
static void test_resolve_generic_fallback_and_missing_pmu(void)
{
  struct x86_core_perf_cfg c;
  struct perf_event_attr a[X86_CORE_NEVENTS];
  int ok[X86_CORE_NEVENTS];

  fresh_root();
  fake_sysfs_write(g_root, "devices/cpu/type", "4\n");
  fake_sysfs_write(g_root, "devices/cpu/format/event", "config:0-7\n");
  fake_sysfs_write(g_root, "devices/cpu/events/instructions", "event=0xc0\n");
  c = cfg();
  assert(x86_core_perf_resolve(SAPPHIRE_RAPIDS, &c, a, ok) == INTEL_FULL_EVENTS);
  assert_counting_attr(&a[X86_CORE_INSTRUCTIONS], CPU_TYPE, 0xc0);
  assert_counting_attr(&a[X86_CORE_CYCLES], PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES);
  assert_counting_attr(&a[X86_CORE_REF_CYCLES], PERF_TYPE_HARDWARE, PERF_COUNT_HW_REF_CPU_CYCLES);
  fake_sysfs_write(g_root, "devices/cpu/events/instructions", "bogus=0x1\n");
  assert(x86_core_perf_resolve(SAPPHIRE_RAPIDS, &c, a, ok) == INTEL_FULL_EVENTS);
  assert_counting_attr(&a[X86_CORE_INSTRUCTIONS], PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS);
  fresh_root();
  fake_sysfs_mkdir(g_root, "devices/cpu");
  assert(x86_core_perf_resolve(SAPPHIRE_RAPIDS, &c, a, ok) == -1);
  fresh_root();
  fake_sysfs_write(g_root, "devices/msr/type", "9\n");
  assert(x86_core_perf_resolve(AMD_TURIN, &c, a, ok) == -1);
  assert(x86_core_perf_resolve(AMD_TURIN, &c, NULL, ok) == -1);
  assert(x86_core_perf_resolve(AMD_TURIN, &c, a, NULL) == -1);
}

/* auto resolves to @p want with interval file content @p interval (NULL = no file) and tick
 * @p tick_ns; @p warns: the auto warning count expected in DEBUG builds. */
static void check_resolve_mode(const char *interval, long long tick_ns, enum cpu_counter_mode want,
                               int warns)
{
  struct x86_core_perf_cfg c = cfg_mode(CPU_COUNTER_MODE_AUTO);
  char path[700];
  FILE *f = tmpfile();
  int saved[2], logged;

  snprintf(path, sizeof(path), "%s/cpu/perf_event_mux_interval_ms", g_dev);
  if (interval != NULL)
    fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", interval);
  else
    unlink(path);
  c.tick_ns = tick_ns;
  assert(f != NULL);
  capture_logs(f, saved);
  assert(x86_core_perf_resolve_mode(&c) == want);
  release_logs(f, saved);
  logged = count_lines(f, "cpu_counter_mode auto", NULL, 0);
  fclose(f);
#ifdef DEBUG
  assert(logged == warns);
#else
  (void)logged; /* release builds send warnings to syslog */
  (void)warns;
#endif
}

/* auto = full only when the site raised the interval above one timer tick. */
static void test_resolve_mode_auto(void)
{
  const enum cpu_counter_mode RED = CPU_COUNTER_MODE_REDUCED, FULL = CPU_COUNTER_MODE_FULL;
  struct x86_core_perf_cfg c;

  make_tree(0, 1);
  check_resolve_mode("1\n", TICK_1MS, RED, 0);
  check_resolve_mode("4\n", TICK_1MS, FULL, 0);
  check_resolve_mode("1000\n", TICK_1MS, FULL, 0);
  check_resolve_mode("4\n", 4 * TICK_1MS, RED, 0);
  check_resolve_mode("10\n", 4 * TICK_1MS, FULL, 0);
  check_resolve_mode("3\n", 3333333LL, RED, 0); /* HZ=300: default 3 ms */
  check_resolve_mode("4\n", 3333333LL, FULL, 0);
  check_resolve_mode("2\n", 100000LL, FULL, 0); /* sub-ms tick: default 1 ms */
  /* Unreadable, unparsable or < 1 interval, or no tick: reduced and one warning. */
  check_resolve_mode(NULL, TICK_1MS, RED, 1);
  check_resolve_mode("abc\n", TICK_1MS, RED, 1);
  check_resolve_mode("0\n", TICK_1MS, RED, 1);
  check_resolve_mode("10\n", -1LL, RED, 1);
  /* Explicit modes come back unchanged without reading anything. */
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "1000\n");
  c = cfg_mode(RED);
  assert(x86_core_perf_resolve_mode(&c) == RED);
  c = cfg_mode(FULL);
  c.tick_ns = -1;
  assert(x86_core_perf_resolve_mode(&c) == FULL);
}

/* A set that fits opens every event ungrouped and enabled on every CPU, never pinned; the plan
 * says G 1, the rotator is registered and cleanup closes everything. */
static void test_begin_opens_per_cpu_never_pinned(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  struct x86_core_plan p;
  int i, cpu, e;

  make_tree(0, 1);
  reset_fakes();
  c = cfg();
  assert(x86_core_perf_begin(2, SAPPHIRE_RAPIDS, &c) == 0);
  assert(x86_core_perf_ready() && x86_core_perf_mode() == CPU_COUNTER_MODE_FULL);
  assert(perf_rotate_core() != NULL && perf_rotate_groups(perf_rotate_core()) == 1);
  assert(g_fake_perf_n == 2 * INTEL_FULL_EVENTS && g_fake_ioctl_n == 0);
  for (i = 0; i < g_fake_perf_n; i++) {
    assert(g_fake_perf_calls[i].pinned == 0 && g_fake_perf_calls[i].exclusive == 0);
    assert(g_fake_perf_calls[i].read_format == SCALED_FORMAT);
    assert(g_fake_perf_calls[i].type == CPU_TYPE && g_fake_perf_calls[i].enabled);
  }
  for (cpu = 0; cpu < 2; cpu++)
    assert(fake_perf_find(CPU_TYPE, 0x03c7, cpu) < 0); /* combined umask: reduced only */
  x86_core_perf_plan(&p);
  assert(p.groups == 1 && p.group[X86_CORE_FP_1_FLOP] == X86_CORE_NOT_OPEN);
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++)
    assert(p.group[e] == PERF_ROTATE_ALWAYS_ON && p.flop_total[e]);
  x86_core_perf_collect_cpu(1, &m);
  assert(!m.have[X86_CORE_AMD_FLOPS] && m.code[X86_CORE_AMD_FLOPS] == STATS_SENTINEL_NOT_PRESENT);
  assert(m.code[X86_CORE_FP_1_FLOP] == STATS_SENTINEL_NOT_PRESENT &&
         !m.plan.flop_total[X86_CORE_FP_1_FLOP]);
  x86_core_perf_cleanup();
  for (i = 0; i < g_fake_perf_n; i++)
    assert(fake_perf_closed(i));
  assert(!x86_core_perf_ready() && x86_core_perf_mode() == CPU_COUNTER_MODE_AUTO);
  assert(perf_rotate_core() == NULL);
  x86_core_perf_plan(&p);
  assert(p.groups == 1 && p.group[X86_CORE_CYCLES] == X86_CORE_NOT_OPEN);
  reset_fakes();
}

/* Intel reduced, HT off, watchdog on (8 gp): cycles (1 slot), instructions and ref-cycles fixed,
 * the 5 FLOP-total members always on (6 of 8); the 6 other per-width events rotate on 2: G = 3.
 * Opens: always-on ungrouped and enabled, members disabled under one PERF_FORMAT_GROUP leader per
 * group, group 0 enabled. Three collects: each rotated event is ROTATED_OUT exactly when its
 * group is not counting, never an always-on one, and its lifetime is wall-scaled to the whole
 * span it covers. */
static void test_intel_reduced_wd_on_g3(void)
{
  struct x86_core_perf_cfg c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  struct x86_core_counts m;
  struct x86_core_plan p;
  unsigned int slots[X86_CORE_NEVENTS];
  char line[512];
  int e, t, i;

  make_tree(0, 1);
  set_watchdog("1\n");
  reset_fakes();
  (void)begin_logged(2, SAPPHIRE_RAPIDS, &c, line, NULL, sizeof(line));
  assert_line(line, V_PREFIX "reduced (requested reduced, interval 1 ms, default 1 ms), 12 general "
                             "slots needed, 8 counters, nmi_watchdog=1: rotated 3");
  x86_core_perf_plan(&p);
  assert(p.groups == 3 && perf_rotate_groups(perf_rotate_core()) == 3);
  intel_slots(slots, 1);
  assert_groups_fit(&p, slots, 8);
  for (e = X86_CORE_INSTRUCTIONS; e <= X86_CORE_FP_8_FLOPS; e++) {
    int ao = e <= X86_CORE_REF_CYCLES || is_reduced_total(e);

    assert((p.group[e] == PERF_ROTATE_ALWAYS_ON) == ao);
    assert(p.flop_total[e] == is_reduced_total(e));
  }
  assert(g_fake_perf_n == 2 * INTEL_REDUCED_EVENTS);
  for (i = 0; i < g_fake_perf_n; i++) {
    const struct fake_perf_call *k = &g_fake_perf_calls[i];
    int grouped = (k->read_format & PERF_FORMAT_GROUP) != 0;

    assert(!k->pinned && !k->exclusive && (k->read_format == SCALED_FORMAT || grouped));
    assert(grouped == k->disabled); /* group members open disabled, always-on enabled */
  }
  assert(fake_perf_groups_enabled(0) == 1 && fake_perf_groups_enabled(1) == 1);
  for (t = 0; t < 3; t++) {
    push_collect(10, TICK_NS, TICK_NS, 0);
    x86_core_perf_collect_cpu(0, &m);
    for (e = X86_CORE_INSTRUCTIONS; e <= X86_CORE_FP_8_FLOPS; e++) {
      int want_out = p.group[e] >= 0 && p.group[e] != t;

      assert(m.have[e]);
      assert(m.code[e] == (want_out ? STATS_SENTINEL_ROTATED_OUT : STATS_SENTINEL_OK));
    }
    x86_core_perf_collect_cpu(1, &m);
    perf_rotate_step(perf_rotate_core());
    assert(fake_perf_groups_enabled(0) == 1);
  }
  /* After one cycle: always-on lifetimes 3 x 10; group g first counted at tick g + 1, scaled by
   * its wall time since open, so its lifetime covers the same span it was rotated out. */
  x86_core_perf_collect_cpu(0, &m); /* nothing pushed: the active group 0 fails to read */
  for (e = X86_CORE_INSTRUCTIONS; e <= X86_CORE_FP_8_FLOPS; e++) {
    if (p.group[e] == PERF_ROTATE_ALWAYS_ON)
      assert(m.life[e] == 30ULL);
    else
      assert(m.life[e] == 10ULL * (unsigned long long)(p.group[e] + 1) && m.measured[e]);
  }
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS intel_reduced_wd_on_g3\n");
}

/* Intel reduced, watchdog off: cycles back on its fixed counter, the 5 members leave 3 counters
 * for the 6 other widths: G = 2. */
static void test_intel_reduced_wd_off_g2(void)
{
  struct x86_core_plan p;
  unsigned int slots[X86_CORE_NEVENTS];
  char line[512];
  int e;

  p = plan_of(ICELAKE_SERVER, 0, CPU_COUNTER_MODE_REDUCED, "0\n", 0, line, sizeof(line));
  assert_line(line, V_PREFIX "reduced (requested reduced, interval 1 ms, default 1 ms), 11 general "
                             "slots needed, 8 counters, nmi_watchdog=0: rotated 2");
  intel_slots(slots, 0);
  assert(p.groups == 2);
  assert_groups_fit(&p, slots, 8);
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_8_FLOPS; e++)
    assert((p.group[e] >= 0) == !is_reduced_total(e));
  assert(p.group[X86_CORE_CYCLES] == PERF_ROTATE_ALWAYS_ON);
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS intel_reduced_wd_off_g2\n");
}

/* Intel full at the default interval, watchdog on: cycles (1 slot) and instructions always on,
 * the 8 per-width events (the full FLOP-total set) rotate on 7 counters: G = 2; the combined
 * reduced umasks are not opened (they feed no key in full). */
static void test_intel_full_wd_on_g2(void)
{
  struct x86_core_plan p;
  unsigned int slots[X86_CORE_NEVENTS];
  char line[512];
  int e;

  p = plan_of(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_FULL, "1\n", 0, line, sizeof(line));
  assert_line(line, V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 9 general slots "
                             "needed, 8 counters, nmi_watchdog=1: rotated 2");
  intel_slots(slots, 1);
  assert(p.groups == 2);
  assert_groups_fit(&p, slots, 8);
  assert(p.group[X86_CORE_CYCLES] == PERF_ROTATE_ALWAYS_ON);
  assert(p.group[X86_CORE_INSTRUCTIONS] == PERF_ROTATE_ALWAYS_ON);
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++)
    assert(p.group[e] >= 0 && p.flop_total[e]);
  for (e = X86_CORE_FP_1_FLOP; e <= X86_CORE_FP_8_FLOPS; e++)
    assert(p.group[e] == X86_CORE_NOT_OPEN && fake_perf_find(CPU_TYPE, 0x03c7, 0) < 0);
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS intel_full_wd_on_g2\n");
}

/* Intel full, watchdog off: 8 general events on 8 counters fit: one ungrouped open, G = 1. */
static void test_intel_full_wd_off_fits(void)
{
  struct x86_core_plan p;
  char line[512];
  int e, i;

  p = plan_of(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_FULL, "0\n", 0, line, sizeof(line));
  assert_line(line, V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 8 general slots "
                             "needed, 8 counters, nmi_watchdog=0: fits");
  assert(p.groups == 1);
  for (e = X86_CORE_INSTRUCTIONS; e <= X86_CORE_FP_512B_SINGLE; e++)
    assert(p.group[e] == PERF_ROTATE_ALWAYS_ON);
  for (i = 0; i < g_fake_perf_n; i++)
    assert(g_fake_perf_calls[i].read_format == SCALED_FORMAT);
  assert(g_fake_ioctl_n == 0);
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS intel_full_wd_off_fits\n");
}

/* Intel HT on (4 gp), watchdog on, reduced: even the FLOP-total set does not fit beside cycles,
 * so it rotates too; cycles and instructions stay on: 11 events on 3 counters, G = 4; one WARN
 * naming G. */
static void test_intel_ht_on_reduced_g4(void)
{
  struct x86_core_perf_cfg c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  struct x86_core_plan p;
  unsigned int slots[X86_CORE_NEVENTS];
  char line[512];
  int warns, e;

  make_tree(0, 1);
  set_watchdog("1\n");
  reset_fakes();
  c.gp_counters = 4;
  warns = begin_logged(1, SKYLAKE_X, &c, line, NULL, sizeof(line));
  assert_line(line, V_PREFIX "reduced (requested reduced, interval 1 ms, default 1 ms), 12 general "
                             "slots needed, 4 counters, nmi_watchdog=1: rotated 4");
#ifdef DEBUG
  assert(warns == 1);
#else
  (void)warns;
#endif
  x86_core_perf_plan(&p);
  intel_slots(slots, 1);
  assert(p.groups == 4);
  assert_groups_fit(&p, slots, 4);
  assert(p.group[X86_CORE_CYCLES] == PERF_ROTATE_ALWAYS_ON);
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_8_FLOPS; e++)
    assert(p.group[e] >= 0);
  x86_core_perf_cleanup();
  /* Full with the same counters: no WARN (the full always-on set, cycles, still fits). */
  c.mode = CPU_COUNTER_MODE_FULL;
  reset_fakes();
  warns = begin_logged(1, SKYLAKE_X, &c, line, NULL, sizeof(line));
  assert(warns == 0 && strstr(line, "9 general slots needed, 4 counters") != NULL);
  assert(strstr(line, ": rotated 3") != NULL);
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS intel_ht_on_reduced_g4\n");
}

/* Zen3 / Zen4: instructions, cycles and the FLOP total (a pair) = 4 of 5 (watchdog on) or 6:
 * fits in every mode, G = 1, no group opened. */
static void test_zen4_fits_every_mode(void)
{
  static const processor_t classes[] = {AMD_MILAN, AMD_GENOA};
  static const enum cpu_counter_mode modes[] = {CPU_COUNTER_MODE_REDUCED, CPU_COUNTER_MODE_FULL,
                                                CPU_COUNTER_MODE_AUTO};
  static const char *const wds[] = {"1\n", "0\n"};
  struct x86_core_plan p;
  char line[512];
  size_t k, m, w;
  int i;

  for (k = 0; k < 2; k++)
    for (m = 0; m < 3; m++)
      for (w = 0; w < 2; w++) {
        p = plan_of(classes[k], 1, modes[m], wds[w], 6, line, sizeof(line));
        assert(strstr(line, "4 general slots needed, 6 counters") != NULL);
        assert(strstr(line, ": fits") != NULL && p.groups == 1);
        assert(g_fake_perf_n == 3 && fake_perf_find(CPU_TYPE, 0xff03, 0) >= 0);
        for (i = 0; i < g_fake_perf_n; i++)
          assert(!(g_fake_perf_calls[i].read_format & PERF_FORMAT_GROUP));
        assert(p.flop_total[X86_CORE_AMD_FLOPS] && p.group[X86_CORE_AMD_FLOPS] == -1);
        x86_core_perf_cleanup();
      }
  reset_fakes();
  printf("PASS zen4_fits_every_mode\n");
}

/* Zen5, watchdog on (5 free): the DP pair (4) cannot share a group beside cycles + instructions +
 * the FLOP total, so only the total stays always on; cycles, instructions, PD and SD rotate on 3:
 * G = 2, PD and SD in different groups, in reduced and full alike. */
static void test_zen5_wd_on_g2_cycles_rotate(void)
{
  static const enum cpu_counter_mode modes[] = {CPU_COUNTER_MODE_REDUCED, CPU_COUNTER_MODE_FULL};
  struct x86_core_plan p;
  char line[512];
  size_t m;

  for (m = 0; m < 2; m++) {
    p = plan_of(AMD_TURIN, 1, modes[m], "1\n", 6, line, sizeof(line));
    assert(strstr(line, "8 general slots needed, 6 counters, nmi_watchdog=1: rotated 2") != NULL);
    assert(p.groups == 2 && perf_rotate_groups(perf_rotate_core()) == 2);
    assert(p.group[X86_CORE_AMD_FLOPS] == PERF_ROTATE_ALWAYS_ON);
    assert(p.group[X86_CORE_CYCLES] >= 0 && p.group[X86_CORE_INSTRUCTIONS] >= 0);
    assert(p.group[X86_CORE_AMD_RET_INSTR] == p.group[X86_CORE_INSTRUCTIONS]); /* alias */
    assert(p.group[X86_CORE_AMD_FLOPS_DP_PD] >= 0 && p.group[X86_CORE_AMD_FLOPS_DP_SD] >= 0);
    assert(p.group[X86_CORE_AMD_FLOPS_DP_PD] != p.group[X86_CORE_AMD_FLOPS_DP_SD]);
    assert(p.flop_total[X86_CORE_AMD_FLOPS] && !p.flop_total[X86_CORE_AMD_FLOPS_DP_PD]);
    x86_core_perf_cleanup();
  }
  reset_fakes();
  printf("PASS zen5_wd_on_g2_cycles_rotate\n");
}

/* Zen5, watchdog off (6 free): the total always on, {PD, SD} and {cycles, instructions} on 4:
 * G = 2 with the DP pair in one group. */
static void test_zen5_wd_off_g2_dp_cogrouped(void)
{
  struct x86_core_plan p;
  char line[512];

  p = plan_of(AMD_TURIN, 1, CPU_COUNTER_MODE_REDUCED, "0\n", 6, line, sizeof(line));
  assert(strstr(line, "8 general slots needed, 6 counters, nmi_watchdog=0: rotated 2") != NULL);
  assert(p.groups == 2);
  assert(p.group[X86_CORE_AMD_FLOPS] == PERF_ROTATE_ALWAYS_ON);
  assert(p.group[X86_CORE_AMD_FLOPS_DP_PD] >= 0);
  assert(p.group[X86_CORE_AMD_FLOPS_DP_PD] == p.group[X86_CORE_AMD_FLOPS_DP_SD]);
  assert(p.group[X86_CORE_CYCLES] == p.group[X86_CORE_INSTRUCTIONS]);
  assert(p.group[X86_CORE_CYCLES] != p.group[X86_CORE_AMD_FLOPS_DP_PD]);
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS zen5_wd_off_g2_dp_cogrouped\n");
}

/* No key is DISABLED in any mode: every class x mode x watchdog x counter budget, over G + 1
 * collects: no event code is DISABLED, every event that feeds a key opens and measures. */
static void test_no_key_disabled_any_mode(void)
{
  static const struct {
    processor_t proc;
    int amd;
  } classes[] = {{SAPPHIRE_RAPIDS, 0}, {SKYLAKE_X, 0}, {GRANITE_RAPIDS, 0}, {SIERRA_FOREST, 0},
                 {AMD_MILAN, 1},       {AMD_GENOA, 1}, {AMD_TURIN, 1},      {AMD_ROME, 1}};
  static const enum cpu_counter_mode modes[] = {CPU_COUNTER_MODE_REDUCED, CPU_COUNTER_MODE_FULL,
                                                CPU_COUNTER_MODE_AUTO};
  static const char *const wds[] = {"1\n", "0\n"};
  static const unsigned int counters[] = {0, 4};
  struct x86_core_counts m;
  size_t k, md, w, n;
  int e, t;

  for (k = 0; k < sizeof(classes) / sizeof(classes[0]); k++)
    for (md = 0; md < 3; md++)
      for (w = 0; w < 2; w++)
        for (n = 0; n < 2; n++) {
          struct x86_core_plan p;
          char line[512];
          unsigned char measured[X86_CORE_NEVENTS] = {0};

          p = plan_of(classes[k].proc, classes[k].amd, modes[md], wds[w], counters[n], line,
                      sizeof(line));
          for (t = 0; t <= p.groups; t++) {
            push_collect(5, TICK_NS, TICK_NS, 0);
            collect_all(1, &m);
            for (e = 0; e < X86_CORE_NEVENTS; e++) {
              assert(m.code[e] != STATS_SENTINEL_DISABLED);
              measured[e] |= m.code[e] == STATS_SENTINEL_OK;
            }
          }
          for (e = 0; e < X86_CORE_NEVENTS; e++)
            assert(p.group[e] == X86_CORE_NOT_OPEN || measured[e]);
          x86_core_perf_cleanup();
        }
  reset_fakes();
  printf("PASS no_key_disabled_any_mode\n");
}

/* The verdict line ends `rotated <G>` and the next line names the always-on events and each
 * group (SPR reduced, watchdog on); fits and opened sets log no group line. */
static void test_verdict_line_rotated(void)
{
  struct x86_core_perf_cfg c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  char line[1024], groups[1024];

  make_tree(0, 1);
  set_watchdog("1\n");
  reset_fakes();
  (void)begin_logged(1, EMERALD_RAPIDS, &c, line, groups, sizeof(line));
  assert_line(line, V_PREFIX "reduced (requested reduced, interval 1 ms, default 1 ms), 12 general "
                             "slots needed, 8 counters, nmi_watchdog=1: rotated 3, unverified on "
                             "this class");
  assert_line(groups, G_PREFIX " instructions cycles ref_cycles fp_128b_double fp_512b_single "
                               "fp_1_flop fp_4_flops fp_8_flops; group 0: fp_scalar_double "
                               "fp_scalar_single; group 1: fp_128b_single fp_256b_double; group "
                               "2: fp_256b_single fp_512b_double");
  x86_core_perf_cleanup();
  set_watchdog("0\n");
  c.mode = CPU_COUNTER_MODE_FULL;
  reset_fakes();
  (void)begin_logged(1, SAPPHIRE_RAPIDS, &c, line, groups, sizeof(line));
  assert(strstr(line, ": fits") != NULL && groups[0] == '\0');
  x86_core_perf_cleanup();
  /* Unreadable watchdog: assumed on, logged unknown. */
  set_watchdog(NULL);
  reset_fakes();
  (void)begin_logged(1, SAPPHIRE_RAPIDS, &c, line, NULL, sizeof(line));
  assert(strstr(line, "nmi_watchdog=unknown: rotated 2") != NULL);
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS verdict_line_rotated\n");
}

/* full with a raised mux interval (auto resolved to full, or explicit full) opens the whole set
 * ungrouped and the kernel multiplexes it (`opened`, G 1, solo share free / slots); explicit
 * reduced with the same raised interval still rotates. */
static void test_full_raised_interval_opens_whole(void)
{
  static const uint64_t fixed[2] = {0xc0, 0x0300};
  static const enum cpu_counter_mode modes[] = {CPU_COUNTER_MODE_AUTO, CPU_COUNTER_MODE_FULL};
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  struct x86_core_plan p;
  char line[512];
  size_t k;
  int i;

  for (k = 0; k < 2; k++) {
    make_tree(0, 1);
    set_watchdog("1\n");
    fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "10\n");
    reset_fakes();
    c = cfg_mode(modes[k]);
    (void)begin_logged(1, SAPPHIRE_RAPIDS, &c, line, NULL, sizeof(line));
    assert(strstr(line, "full (requested ") != NULL);
    assert(strstr(line, "interval 10 ms, default 1 ms), 9 general slots needed, 8 counters, "
                        "nmi_watchdog=1: opened") != NULL);
    x86_core_perf_plan(&p);
    assert(p.groups == 1 && g_fake_perf_n == INTEL_FULL_EVENTS);
    for (i = 0; i < g_fake_perf_n; i++)
      assert(g_fake_perf_calls[i].read_format == SCALED_FORMAT && g_fake_perf_calls[i].enabled);
    g_fixed = fixed;
    g_nfixed = 2;
    push_collect(10, 900, 800, 0);
    x86_core_perf_collect_cpu(0, &m);
    g_nfixed = 0;
    /* 2 fixed x 900 + 9 general x 900 x 8/9 */
    assert(m.have_solo && m.pmu_solo_ns == 1800ULL + 7200ULL);
    x86_core_perf_cleanup();
  }
  c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  reset_fakes();
  (void)begin_logged(1, SAPPHIRE_RAPIDS, &c, line, NULL, sizeof(line));
  assert(strstr(line, "interval 10 ms, default 1 ms), 12 general slots needed, 8 counters, "
                      "nmi_watchdog=1: rotated 3") != NULL);
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS full_raised_interval_opens_whole\n");
}

/* AMD sysfs `instructions` is raw 0xc0, the same counter as amd_ret_instr: opened once, both
 * events report its reading and code (Genoa: always on). */
static void test_amd_shared_counter_opened_once(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  int ins;

  make_tree(1, 1);
  reset_fakes();
  c = cfg();
  assert(x86_core_perf_begin(2, AMD_GENOA, &c) == 0);
  assert(g_fake_perf_n == 2 * 3);
  ins = fake_perf_find(CPU_TYPE, 0xc0, 1);
  assert(ins >= 0);
  fake_perf_push(ins, 300, 900, 300);
  x86_core_perf_collect_cpu(1, &m);
  assert(m.have[X86_CORE_INSTRUCTIONS] && m.have[X86_CORE_AMD_RET_INSTR]);
  assert(m.life[X86_CORE_INSTRUCTIONS] == 900ULL && m.life[X86_CORE_AMD_RET_INSTR] == 900ULL);
  assert(m.code[X86_CORE_AMD_RET_INSTR] == STATS_SENTINEL_OK && m.measured[X86_CORE_AMD_RET_INSTR]);
  assert(m.code[X86_CORE_AMD_FLOPS] == STATS_SENTINEL_READ_FAILED); /* nothing pushed */
  assert(!m.measured[X86_CORE_AMD_FLOPS]);
  assert(!m.have[X86_CORE_REF_CYCLES] && m.code[X86_CORE_REF_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  x86_core_perf_cleanup();
  reset_fakes();
}

static void begin_with_failed_open(int err, enum stats_sentinel want)
{
  struct x86_core_perf_cfg c = cfg();
  struct x86_core_counts m;
  FILE *f = tmpfile();
  int saved[2], cpu, logged;

  assert(f != NULL);
  reset_fakes();
  fake_perf_fail_errno(0x02c7, -1, err); /* fp_scalar_single fails on every CPU */
  capture_logs(f, saved);
  assert(x86_core_perf_begin(4, ICELAKE_SERVER, &c) == 0);
  release_logs(f, saved);
  logged = count_lines(f, "fp_scalar_single open failed on 4 of 4 CPU(s)", NULL, 0);
  fclose(f);
#ifdef DEBUG
  assert(logged == 1); /* once per event, not per CPU */
#else
  (void)logged; /* release builds send warnings to syslog */
#endif
  assert(g_fake_perf_n == 4 * (INTEL_FULL_EVENTS - 1));
  for (cpu = 0; cpu < 4; cpu++) {
    x86_core_perf_collect_cpu(cpu, &m);
    assert(!m.have[X86_CORE_FP_SCALAR_SINGLE] && m.life[X86_CORE_FP_SCALAR_SINGLE] == 0);
    assert(m.code[X86_CORE_FP_SCALAR_SINGLE] == (unsigned char)want);
    assert(m.have[X86_CORE_FP_SCALAR_DOUBLE] && m.have[X86_CORE_FP_128B_DOUBLE]);
  }
  x86_core_perf_cleanup();
  reset_fakes();
}

static void test_failed_open_codes_logged_once(void)
{
  make_tree(0, 1);
  begin_with_failed_open(EACCES, STATS_SENTINEL_PERMISSION_DENIED);
  begin_with_failed_open(EPERM, STATS_SENTINEL_PERMISSION_DENIED);
  begin_with_failed_open(EBUSY, STATS_SENTINEL_PMU_BUSY);
  begin_with_failed_open(ENOENT, STATS_SENTINEL_NOT_PRESENT);
  begin_with_failed_open(EOPNOTSUPP, STATS_SENTINEL_NOT_PRESENT);
}

/* A rotated group whose leader fails to open: the next member leads it on that CPU. */
static void test_failed_group_leader(void)
{
  struct x86_core_perf_cfg c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  struct x86_core_counts m;

  make_tree(0, 1);
  set_watchdog("1\n");
  reset_fakes();
  fake_perf_fail_errno(0x01c7, 0, EBUSY); /* fp_scalar_double, group 0's leader, on CPU 0 */
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, &c) == 0);
  assert(fake_perf_groups_enabled(0) == 1);
  push_collect(10, TICK_NS, TICK_NS, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.code[X86_CORE_FP_SCALAR_DOUBLE] == STATS_SENTINEL_PMU_BUSY);
  assert(m.code[X86_CORE_FP_SCALAR_SINGLE] == STATS_SENTINEL_OK);
  assert(m.life[X86_CORE_FP_SCALAR_SINGLE] == 10ULL);
  x86_core_perf_cleanup();
  reset_fakes();
}

static void test_partial_cpu_failure(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;

  make_tree(1, 0);
  reset_fakes();
  fake_perf_fail_errno(0xff03, 1, EBUSY); /* FLOPs pair taken on CPU 1 only */
  c = cfg();
  assert(x86_core_perf_begin(2, AMD_GENOA, &c) == 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.have[X86_CORE_AMD_FLOPS]);
  x86_core_perf_collect_cpu(1, &m);
  assert(!m.have[X86_CORE_AMD_FLOPS] && m.code[X86_CORE_AMD_FLOPS] == STATS_SENTINEL_PMU_BUSY);
  assert(m.have[X86_CORE_CYCLES]);
  x86_core_perf_cleanup();
  reset_fakes();
}

/* A fresh counter measures from open (no seeding collect); value 100 at 25% running scales to
 * 400. */
static void test_collect_scaled_lifetimes(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  int i, e;

  make_tree(0, 1);
  reset_fakes();
  c = cfg();
  assert(x86_core_perf_begin(2, SAPPHIRE_RAPIDS, &c) == 0);
  for (i = 0; i < g_fake_perf_n; i++)
    fake_perf_push(i, 100, 400, 100);
  x86_core_perf_collect_cpu(0, &m);
  for (e = 0; e <= X86_CORE_FP_512B_SINGLE; e++)
    assert(m.have[e] && m.code[e] == STATS_SENTINEL_OK && m.life[e] == 400ULL);
  x86_core_perf_collect_cpu(1, &m);
  assert(m.life[X86_CORE_FP_512B_DOUBLE] == 400ULL);
  x86_core_perf_collect_cpu(9, &m); /* out of range */
  assert(!m.have_times && !m.have[X86_CORE_CYCLES] && m.plan.groups == 1);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  x86_core_perf_collect_cpu(0, NULL);
  x86_core_perf_cleanup();
  x86_core_perf_collect_cpu(0, &m); /* not ready */
  assert(!m.have_times && m.code[X86_CORE_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  reset_fakes();
}

/* One CPU of class @p proc in @p mode with watchdog @p wd: begin, one collect of 1000 ns enabled
 * on every counting fd (configs in @p fixed run all of it, the others @p gen_run ns). */
static void sharing_tick(processor_t proc, int amd, enum cpu_counter_mode mode, const char *wd,
                         const uint64_t *fixed, int nfixed, uint64_t gen_run,
                         struct x86_core_counts *m)
{
  struct x86_core_perf_cfg c = cfg_mode(mode);

  make_tree(amd, !amd);
  set_watchdog(wd);
  reset_fakes();
  assert(x86_core_perf_begin(1, proc, &c) == 0);
  g_fixed = fixed;
  g_nfixed = nfixed;
  push_collect(10, TICK_NS, gen_run, 0);
  g_nfixed = 0;
  x86_core_perf_collect_cpu(0, m);
}

/* Intel: fixed counters run all the time; a fitting or self-rotated set has solo share 1 on
 * every counting general slot; rotated-out events add no time. */
static void test_sharing_intel_fixed_and_general(void)
{
  static const uint64_t fixed3[3] = {0xc0, 0x3c, 0x0300};
  static const uint64_t fixed2[2] = {0xc0, 0x0300};
  struct x86_core_counts m;

  /* full, watchdog off: 8 general on 8 counters. */
  sharing_tick(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_FULL, "0\n", fixed3, 3, 1000, &m);
  assert(m.have_times && m.have_solo);
  assert(m.pmu_enabled_ns == 11000ULL && m.pmu_running_ns == 11000ULL);
  assert(m.pmu_solo_ns == 11000ULL);
  x86_core_perf_cleanup();
  /* full, watchdog on: G = 2; group 0 (7 widths) counts beside the 3 always-on. */
  sharing_tick(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_FULL, "1\n", fixed2, 2, 1000, &m);
  assert(m.pmu_enabled_ns == 10000ULL && m.pmu_solo_ns == 10000ULL);
  x86_core_perf_cleanup();
  /* reduced, watchdog on: 8 always-on + group 0 (2 widths). */
  sharing_tick(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_REDUCED, "1\n", fixed2, 2, 1000, &m);
  assert(m.pmu_enabled_ns == 10000ULL && m.pmu_solo_ns == 10000ULL);
  x86_core_perf_cleanup();
  reset_fakes();
}

/* AMD: self-rotated Zen5 counts the always-on total and the active group at share 1; Zen3 /
 * Zen4 fit. */
static void test_sharing_amd(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;

  /* Turin, watchdog on: total + group 0 (two events). */
  sharing_tick(AMD_TURIN, 1, CPU_COUNTER_MODE_FULL, "1\n", NULL, 0, 1000, &m);
  assert(m.have_solo && m.pmu_enabled_ns == 3000ULL && m.pmu_solo_ns == 3000ULL);
  x86_core_perf_cleanup();
  sharing_tick(AMD_MILAN, 1, CPU_COUNTER_MODE_FULL, "1\n", NULL, 0, 1000, &m);
  assert(m.pmu_enabled_ns == 3000ULL && m.pmu_solo_ns == 3000ULL);
  x86_core_perf_cleanup();
  /* FLOP pair unavailable on every CPU: 2 single slots, solo share 1. */
  make_tree(1, 0);
  reset_fakes();
  fake_perf_fail_errno(0xff03, -1, EBUSY);
  c = cfg();
  assert(x86_core_perf_begin(1, AMD_MILAN, &c) == 0);
  push_collect(10, TICK_NS, 1000, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.pmu_enabled_ns == 2000ULL && m.pmu_solo_ns == 2000ULL && m.pmu_running_ns == 2000ULL);
  x86_core_perf_cleanup();
  reset_fakes();
}

/* A class without a verified row has no known counter budget: opened whole, times, no solo. */
static void test_sharing_unknown_class_no_solo(void)
{
  struct x86_core_counts m;
  char line[512];

  (void)plan_of(SIERRA_FOREST, 0, CPU_COUNTER_MODE_REDUCED, "1\n", 0, line, sizeof(line));
  assert(strstr(line, "3 general slots needed, 0 counters, nmi_watchdog=1: opened") != NULL);
  push_collect(10, TICK_NS, 400, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.have_times && !m.have_solo);
  assert(m.pmu_enabled_ns == 3000ULL && m.pmu_running_ns == 1200ULL && m.pmu_solo_ns == 0);
  assert(m.code[X86_CORE_FP_1_FLOP] == STATS_SENTINEL_NOT_PRESENT && !m.have[X86_CORE_FP_1_FLOP]);
  x86_core_perf_cleanup();
  reset_fakes();
}

static long long g_cont_now_ns;

static long long fake_contention_clock(void)
{
  return g_cont_now_ns;
}

static const uint64_t g_spr_fixed[2] = {0xc0, 0x0300};

/* SPR, one CPU, watchdog on (instructions and ref-cycles on fixed counters), window 3, hold 60 s
 * on the fake clock; one empty seeding collect. */
static void begin_contention_keep_tree(enum cpu_counter_mode mode)
{
  struct x86_core_perf_cfg c = cfg_mode(mode);
  struct x86_core_counts m;

  reset_fakes();
  g_cont_now_ns = 0;
  pmu_contention_rate_reset_for_test();
  c.contention.window = 3;
  c.contention.hold_s = 60.0;
  c.contention.clock_ns = fake_contention_clock;
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, &c) == 0);
  push_collect(0, 0, 0, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE); /* nothing measured */
  g_fixed = g_spr_fixed;
  g_nfixed = 2;
}

static void begin_contention(enum cpu_counter_mode mode)
{
  make_tree(0, 1);
  set_watchdog("1\n");
  begin_contention_keep_tree(mode);
}

static int flop_codes_are(const struct x86_core_counts *m, unsigned char code)
{
  size_t k;

  for (k = 0; k < N_REDUCED_TOTAL; k++)
    if (m->code[g_intel_reduced_total[k]] != code)
      return 0;
  return 1;
}

/* Reduced: an outside holder (general events at 24% running) gates the FLOP-total members from
 * the first measured collect (PMU_CONTENDED); other events keep their codes; the lifetimes keep
 * growing; recovery after the hold publishes again (one ENTER, one LEAVE); collect opens and
 * closes nothing. */
static void test_contention_reduced_gates_flop_events(void)
{
  struct x86_core_counts m;
  unsigned long long last = 0;
  int n_open, i;

  begin_contention(CPU_COUNTER_MODE_REDUCED);
  n_open = g_fake_perf_n;
  push_collect(100, 1000, 240, 0);
  x86_core_perf_collect_cpu(0, &m);
  perf_rotate_step(perf_rotate_core());
  assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
  assert(m.code[X86_CORE_INSTRUCTIONS] == STATS_SENTINEL_OK);
  assert(m.code[X86_CORE_FP_SCALAR_DOUBLE] != STATS_SENTINEL_PMU_CONTENDED); /* not a member */
  assert(x86_core_perf_contention_tick() == PMU_CONTENTION_ENTER);
  for (i = 0; i < 5; i++) {
    push_collect(100, 1000, 240, 0);
    x86_core_perf_collect_cpu(0, &m);
    perf_rotate_step(perf_rotate_core());
    assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
    assert(m.life[X86_CORE_FP_8_FLOPS] > last); /* the lifetime keeps the scaled estimate */
    last = m.life[X86_CORE_FP_8_FLOPS];
    assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  }
  /* A pinned holder: the event never ran this collect, so NOT_SCHEDULED, not PMU_CONTENDED. */
  push_collect(100, 1000, 240, 0x60c7);
  x86_core_perf_collect_cpu(0, &m);
  perf_rotate_step(perf_rotate_core());
  assert(m.code[X86_CORE_FP_8_FLOPS] == STATS_SENTINEL_NOT_SCHEDULED);
  assert(m.code[X86_CORE_FP_4_FLOPS] == STATS_SENTINEL_PMU_CONTENDED);
  x86_core_perf_contention_tick();
  /* Holder gone: still gated inside the hold, published again after it. */
  push_collect(100, 1000, 1000, 0);
  x86_core_perf_collect_cpu(0, &m);
  perf_rotate_step(perf_rotate_core());
  assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
  x86_core_perf_contention_tick();
  g_cont_now_ns = 61LL * 1000000000LL;
  push_collect(100, 1000, 1000, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(flop_codes_are(&m, STATS_SENTINEL_OK));
  assert(m.life[X86_CORE_FP_8_FLOPS] >= last);
  assert(x86_core_perf_contention_tick() == PMU_CONTENTION_LEAVE);
  assert(g_fake_perf_n == n_open);
  for (i = 0; i < n_open; i++)
    assert(!fake_perf_closed(i));
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
}

/* Gated in reduced with the FLOP-total set rotating (HT on): a member whose group is rotated out
 * is PMU_CONTENDED too, so a withheld interval is never bridged as ROTATED_OUT. */
static void test_contention_gates_rotated_out_members(void)
{
  struct x86_core_perf_cfg c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  struct x86_core_counts m;
  size_t k;

  make_tree(0, 1);
  set_watchdog("1\n");
  reset_fakes();
  pmu_contention_rate_reset_for_test();
  g_cont_now_ns = 0;
  c.gp_counters = 4;
  c.contention.window = 3;
  c.contention.hold_s = 60.0;
  c.contention.clock_ns = fake_contention_clock;
  assert(x86_core_perf_begin(1, SKYLAKE_X, &c) == 0);
  g_fixed = g_spr_fixed;
  g_nfixed = 2;
  push_collect(100, 1000, 240, 0);
  x86_core_perf_collect_cpu(0, &m);
  for (k = 0; k < N_REDUCED_TOTAL; k++)
    assert(m.code[g_intel_reduced_total[k]] == STATS_SENTINEL_PMU_CONTENDED);
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
}

/* Full (explicit, rotated; and auto with a raised interval, opened): the same holder WARNs
 * (ENTER) but never gates. */
static void test_contention_full_warns_without_gating(void)
{
  struct x86_core_counts m;
  int i, e;

  for (i = 0; i < 2; i++) {
    begin_contention(i == 0 ? CPU_COUNTER_MODE_FULL : CPU_COUNTER_MODE_AUTO);
    if (i == 1) { /* auto resolved reduced at the stock interval: redo with a raised one */
      x86_core_perf_cleanup();
      fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "10\n");
      begin_contention_keep_tree(CPU_COUNTER_MODE_AUTO);
    }
    assert(x86_core_perf_mode() == CPU_COUNTER_MODE_FULL);
    push_collect(100, 1000, 200, 0);
    x86_core_perf_collect_cpu(0, &m);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++)
      assert(m.code[e] == STATS_SENTINEL_OK || m.code[e] == STATS_SENTINEL_ROTATED_OUT);
    assert(x86_core_perf_contention_tick() == PMU_CONTENTION_ENTER);
    g_nfixed = 0;
    x86_core_perf_cleanup();
  }
  reset_fakes();
}

/* The monitor's own rotation is no contention: every counting fd runs its whole enabled time, in
 * full (rotated) and in reduced, so nothing WARNs or gates. */
static void test_contention_self_rotation_is_not_contention(void)
{
  struct x86_core_counts m;
  int i, k;

  for (k = 0; k < 2; k++) {
    begin_contention(k == 0 ? CPU_COUNTER_MODE_FULL : CPU_COUNTER_MODE_REDUCED);
    for (i = 0; i < 20; i++) {
      push_collect(100, 1000, 1000, 0);
      x86_core_perf_collect_cpu(0, &m);
      perf_rotate_step(perf_rotate_core());
      assert(k == 0 || flop_codes_are(&m, STATS_SENTINEL_OK));
      assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE);
    }
    g_nfixed = 0;
    x86_core_perf_cleanup();
  }
  reset_fakes();
}

/* One collect of CPU 0 with an outside holder leaving the general events @p gen_run of 1000 ns
 * (fixed counters run all of it), the rotation step and the node tick; the tick's log lines go
 * to @p log when not NULL. */
static enum pmu_contention_change holder_collect(uint64_t gen_run, struct x86_core_counts *m,
                                                 FILE *log)
{
  enum pmu_contention_change ch;
  int saved[2];

  push_collect(100, 1000, gen_run, 0);
  x86_core_perf_collect_cpu(0, m);
  perf_rotate_step(perf_rotate_core());
  if (log != NULL)
    capture_logs(log, saved);
  ch = x86_core_perf_contention_tick();
  if (log != NULL)
    release_logs(log, saved);
  return ch;
}

/* The collect right after a reopen: nothing is read, every opened event is READ_FAILED and keeps
 * its lifetime. */
static void assert_gap_collect(const struct x86_core_counts *before)
{
  struct x86_core_counts m;
  int e;

  x86_core_perf_collect_cpu(0, &m);
  perf_rotate_step(perf_rotate_core());
  assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    if (!before->have[e])
      continue;
    assert(m.code[e] == STATS_SENTINEL_READ_FAILED && m.life[e] == before->life[e]);
  }
}

/* A fake perf_event holder (pid 1, never the test) in the holder scan's /proc root (the fake devices dir). */
static void add_holder(void)
{
  char path[700];

  fake_sysfs_write(g_root, "devices/1/comm", "perf\n");
  fake_sysfs_mkdir(g_root, "devices/1/fd");
  snprintf(path, sizeof(path), "%s/1/fd/3", g_dev);
  assert(symlink("anon_inode:[perf_event]", path) == 0);
}

static void remove_holder(void)
{
  char path[700];

  snprintf(path, sizeof(path), "%s/1/fd/3", g_dev);
  assert(unlink(path) == 0);
  snprintf(path, sizeof(path), "%s/1/fd", g_dev);
  assert(rmdir(path) == 0);
  snprintf(path, sizeof(path), "%s/1/comm", g_dev);
  assert(unlink(path) == 0);
  snprintf(path, sizeof(path), "%s/1", g_dev);
  assert(rmdir(path) == 0);
}

/* SPR reduced, watchdog on (cycles + the 5 FLOP-total members always on, 6 widths in 3 groups of
 * 2 on 8 counters): a holder leaving the general events 2/3 of their time enters with m = 8,
 * s = 2/3: budget floor(8 + 8 - 12) = 4. The groups close and reopen for 4 counters (cycles
 * always on, the 11 others on 3: G = 4), the next collect reads nothing. @p n_open gets begin's
 * fd count, @p last the counts before the reopen. */
static void shrink_reduced(int *n_open, struct x86_core_counts *last)
{
  struct x86_core_plan p;
  unsigned int slots[X86_CORE_NEVENTS];
  int i;

  begin_contention(CPU_COUNTER_MODE_REDUCED);
  x86_core_perf_plan(&p);
  assert(p.groups == 3);
  *n_open = g_fake_perf_n;
  (void)stats_format_take_header_request();
  assert(holder_collect(667, last, NULL) == PMU_CONTENTION_ENTER);
  x86_core_perf_plan(&p);
  assert(p.groups == 4 && perf_rotate_groups(perf_rotate_core()) == 4);
  intel_slots(slots, 1);
  assert_groups_fit(&p, slots, 4);
  assert(p.group[X86_CORE_CYCLES] == PERF_ROTATE_ALWAYS_ON);
  for (i = 0; i < *n_open; i++)
    assert(fake_perf_closed(i));
  assert(g_fake_perf_n == 2 * *n_open);
  assert(x86_core_perf_take_replan() && stats_format_take_header_request());
  assert_gap_collect(last);
}

/* Reduced: a holder ENTER with a budget that changes the partition: close, reopen for the
 * budget, a gap collect, then the reopened groups measure (the gated FLOP-total members carry
 * PMU_CONTENDED) and the lifetimes keep growing. */
static void test_holder_enter_shrinks_budget_reopens(void)
{
  struct x86_core_counts last, m;
  int n_open, t, e;

  shrink_reduced(&n_open, &last);
  for (t = 0; t < 3; t++) {
    assert(holder_collect(667, &m, NULL) == PMU_CONTENTION_NONE);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++)
      if (!is_reduced_total(e))
        assert(m.code[e] == STATS_SENTINEL_OK || m.code[e] == STATS_SENTINEL_ROTATED_OUT);
    assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
  }
  assert(m.life[X86_CORE_INSTRUCTIONS] > last.life[X86_CORE_INSTRUCTIONS]);
  assert(m.life[X86_CORE_CYCLES] > last.life[X86_CORE_CYCLES]);
  assert(g_fake_perf_n == 2 * n_open); /* one reopen */
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS holder_enter_shrinks_budget_reopens\n");
}

/* The holder respects the budget, the counters run their whole time: LEAVE after the hold; the
 * holder scan still finds a perf_event holder, so the budget stays (no reopen), scan after scan. */
static void test_holder_stays_budget_stays(void)
{
  struct x86_core_counts last, m;
  struct x86_core_plan p;
  int n_open;

  shrink_reduced(&n_open, &last);
  add_holder();
  g_cont_now_ns = 1000000000LL;
  assert(holder_collect(1000, &m, NULL) == PMU_CONTENTION_NONE); /* the hold starts */
  g_cont_now_ns = 62LL * 1000000000LL;
  assert(holder_collect(1000, &m, NULL) == PMU_CONTENTION_LEAVE);
  g_cont_now_ns = 130LL * 1000000000LL;
  assert(holder_collect(1000, &m, NULL) == PMU_CONTENTION_NONE);
  x86_core_perf_plan(&p);
  assert(p.groups == 4 && g_fake_perf_n == 2 * n_open);
  assert(!x86_core_perf_take_replan() && !stats_format_take_header_request());
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS holder_stays_budget_stays\n");
}

/* When the holder scan finds no holder any more, begin's plan comes back: one reopen (G = 3), a
 * stats header, a gap collect. */
static void test_holder_gone_budget_restored(void)
{
  struct x86_core_counts last, m;
  struct x86_core_plan p;
  int n_open;

  shrink_reduced(&n_open, &last);
  add_holder();
  g_cont_now_ns = 1000000000LL;
  holder_collect(1000, &m, NULL);
  g_cont_now_ns = 62LL * 1000000000LL;
  assert(holder_collect(1000, &m, NULL) == PMU_CONTENTION_LEAVE); /* scan: holder, stays */
  (void)x86_core_perf_take_replan();
  (void)stats_format_take_header_request();
  remove_holder();
  g_cont_now_ns = 123LL * 1000000000LL;
  assert(holder_collect(1000, &m, NULL) == PMU_CONTENTION_NONE);
  x86_core_perf_plan(&p);
  assert(p.groups == 3 && perf_rotate_groups(perf_rotate_core()) == 3);
  assert(g_fake_perf_n == 3 * n_open);
  assert(x86_core_perf_take_replan() && stats_format_take_header_request());
  assert_gap_collect(&m);
  assert(holder_collect(1000, &m, NULL) == PMU_CONTENTION_NONE);
  assert(m.code[X86_CORE_INSTRUCTIONS] == STATS_SENTINEL_OK);
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS holder_gone_budget_restored\n");
}

/* Reduced: a holder whose own events overflow the counters (s = 0.24: 8 + 8 - 33 < 1): no
 * re-plan, no reopen, no header; the WARN says the rotation is the holder's. */
static void test_holder_overflow_no_replan(void)
{
  struct x86_core_counts m;
  struct x86_core_plan p;
  FILE *log = tmpfile();
  int n_open, i;

  assert(log != NULL);
  begin_contention(CPU_COUNTER_MODE_REDUCED);
  n_open = g_fake_perf_n;
  (void)stats_format_take_header_request();
  assert(holder_collect(240, &m, log) == PMU_CONTENTION_ENTER);
  for (i = 0; i < 5; i++)
    assert(holder_collect(240, &m, NULL) == PMU_CONTENTION_NONE);
  x86_core_perf_plan(&p);
  assert(p.groups == 3 && g_fake_perf_n == n_open);
  for (i = 0; i < n_open; i++)
    assert(!fake_perf_closed(i));
  assert(!x86_core_perf_take_replan() && !stats_format_take_header_request());
#ifdef DEBUG
  assert(count_lines(log,
                     "the holder alone overflows the 8 counters: the kernel's rotation is "
                     "the holder's, groups not re-planned",
                     NULL, 0) == 1);
#endif
  fclose(log);
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS holder_overflow_no_replan\n");
}

/* Reduced (SPR, watchdog on: 6 always-on slots + a group of 2): a holder at 2/3 gates the
 * FLOP-total members and shrinks the budget to 4 (G = 4, the members now rotate). Across the
 * reopen the warn and gate state carry: no second ENTER, every member PMU_CONTENDED (also while
 * rotated out); recovery after the hold publishes again and LEAVEs once. */
static void test_reopen_keeps_warn_gate_state(void)
{
  struct x86_core_counts last, m;
  struct x86_core_plan p;
  size_t k;
  int t;

  begin_contention(CPU_COUNTER_MODE_REDUCED);
  assert(holder_collect(667, &last, NULL) == PMU_CONTENTION_ENTER);
  assert(flop_codes_are(&last, STATS_SENTINEL_PMU_CONTENDED));
  x86_core_perf_plan(&p);
  assert(p.groups == 4);
  for (k = 0; k < N_REDUCED_TOTAL; k++)
    assert(p.group[g_intel_reduced_total[k]] >= 0);
  assert_gap_collect(&last);
  for (t = 0; t < 4; t++) {
    assert(holder_collect(667, &m, NULL) == PMU_CONTENTION_NONE);
    assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
  }
  g_cont_now_ns = 1000000000LL;
  holder_collect(1000, &m, NULL);
  assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED)); /* inside the hold */
  g_cont_now_ns = 62LL * 1000000000LL;
  assert(holder_collect(1000, &m, NULL) == PMU_CONTENTION_LEAVE);
  for (k = 0; k < N_REDUCED_TOTAL; k++) {
    unsigned char code = m.code[g_intel_reduced_total[k]];

    assert(code == STATS_SENTINEL_OK || code == STATS_SENTINEL_ROTATED_OUT);
  }
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS reopen_keeps_warn_gate_state\n");
}

/* A reopen asks for one stats header and one schema G republish, and the banner's G (the core
 * rotator's) is the new one; nothing asks before the re-plan. */
static void test_reopen_forces_header(void)
{
  struct x86_core_counts m;

  (void)stats_format_take_header_request();
  begin_contention(CPU_COUNTER_MODE_REDUCED);
  assert(!stats_format_take_header_request() && !x86_core_perf_take_replan());
  assert(holder_collect(667, &m, NULL) == PMU_CONTENTION_ENTER);
  assert(stats_format_take_header_request() == 1 && stats_format_take_header_request() == 0);
  assert(x86_core_perf_take_replan() == 1 && x86_core_perf_take_replan() == 0);
  assert(perf_rotate_groups(perf_rotate_core()) == 4);
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS reopen_forces_header\n");
}

/* One full-mode holder episode on the current begin: ENTER with a holder at @p gen_run (no
 * re-plan: G, fds and flags unchanged), LEAVE after the hold at @p clear_run, and a second ENTER
 * inside the hour, which is only counted. */
static void full_holder_episodes(uint64_t gen_run, uint64_t clear_run, FILE *log)
{
  struct x86_core_counts m;
  struct x86_core_plan p;
  int n_open, groups, i;

  monitor_release_fail_reset_for_test();
  (void)stats_format_take_header_request();
  x86_core_perf_plan(&p);
  groups = p.groups;
  n_open = g_fake_perf_n;
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_FULL);
  assert(holder_collect(gen_run, &m, log) == PMU_CONTENTION_ENTER);
  for (i = 0; i < 3; i++)
    assert(holder_collect(gen_run, &m, log) == PMU_CONTENTION_NONE);
  g_cont_now_ns = 1000000000LL;
  holder_collect(clear_run, &m, log);
  g_cont_now_ns = 62LL * 1000000000LL;
  assert(holder_collect(clear_run, &m, log) == PMU_CONTENTION_LEAVE);
  assert(holder_collect(gen_run, &m, log) == PMU_CONTENTION_NONE); /* window 3 */
  holder_collect(gen_run, &m, log);
  assert(holder_collect(gen_run, &m, log) == PMU_CONTENTION_ENTER);
  assert(monitor_release_fail_count(MONITOR_REL_FAIL_PMU_CONTENTION) == 1);
  x86_core_perf_plan(&p);
  assert(p.groups == groups && perf_rotate_groups(perf_rotate_core()) == groups);
  assert(g_fake_perf_n == n_open);
  for (i = 0; i < n_open; i++)
    assert(!fake_perf_closed(i));
  assert(!x86_core_perf_take_replan() && !stats_format_take_header_request());
}

/* Any effective full keeps its plan beside a holder: conf full at the default interval
 * (self-rotated, G = 2) with a holder that would leave a budget in reduced (s = 2/3: 4 of 8), the
 * same with a holder that alone overflows the counters (s = 0.24), and full with the whole set
 * opened at a raised mux interval (9 slots on 8, solo 8/9). None re-plans; each ENTER WARN names
 * the counter time the monitor loses, inside the one-WARN-per-hour limit (the second episode is
 * only counted). */
static void test_forced_full_holder_data_loss_warn(void)
{
  FILE *log = tmpfile();

  assert(log != NULL);
  begin_contention(CPU_COUNTER_MODE_FULL);
  full_holder_episodes(667, 1000, log);
  g_nfixed = 0;
  x86_core_perf_cleanup();
  begin_contention(CPU_COUNTER_MODE_FULL);
  full_holder_episodes(240, 1000, log);
  g_nfixed = 0;
  x86_core_perf_cleanup();
  make_tree(0, 1);
  set_watchdog("1\n");
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "10\n");
  begin_contention_keep_tree(CPU_COUNTER_MODE_AUTO);
  full_holder_episodes(667, 900, log);
#ifdef DEBUG
  assert(count_lines(log,
                     "cpu_counter_mode full keeps its counter plan beside the holder: the "
                     "monitor shares counters with it and loses counter time",
                     NULL, 0) == 3);
  assert(count_lines(log, "re-planned", NULL, 0) == 0);
#endif
  fclose(log);
  g_nfixed = 0;
  x86_core_perf_cleanup();
  reset_fakes();
  printf("PASS forced_full_holder_data_loss_warn\n");
}

/* The FLOP gate covers only the mode's FLOP-total members: Intel reduced gates 0x04, 0x80 and the
 * combined umasks, never the other widths, cycles or instructions; Zen5 reduced gates the FLOP
 * total, never the DP pair; full never gates. Holder overflow (s = 0.24), no re-plan. */
static void test_gate_only_flop_total_members(void)
{
  struct x86_core_counts m;
  int t, e;

  begin_contention(CPU_COUNTER_MODE_REDUCED);
  for (t = 0; t < 4; t++) {
    holder_collect(240, &m, NULL);
    for (e = 0; e < X86_CORE_NEVENTS; e++)
      assert((m.code[e] == STATS_SENTINEL_PMU_CONTENDED) == (m.have[e] && is_reduced_total(e)));
  }
  g_nfixed = 0;
  x86_core_perf_cleanup();

  begin_contention(CPU_COUNTER_MODE_FULL);
  for (t = 0; t < 4; t++) {
    holder_collect(240, &m, NULL);
    for (e = 0; e < X86_CORE_NEVENTS; e++)
      assert(m.code[e] != STATS_SENTINEL_PMU_CONTENDED);
  }
  g_nfixed = 0;
  x86_core_perf_cleanup();

  {
    struct x86_core_perf_cfg c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
    int saw_pd = 0;

    make_tree(1, 0);
    set_watchdog("1\n");
    reset_fakes();
    pmu_contention_rate_reset_for_test();
    g_cont_now_ns = 0;
    c.gp_counters = 6;
    c.contention.window = 3;
    c.contention.hold_s = 60.0;
    c.contention.clock_ns = fake_contention_clock;
    assert(x86_core_perf_begin(1, AMD_TURIN, &c) == 0);
    for (t = 0; t < 4; t++) {
      holder_collect(240, &m, NULL);
      assert(m.code[X86_CORE_AMD_FLOPS] == STATS_SENTINEL_PMU_CONTENDED);
      for (e = X86_CORE_AMD_FLOPS_DP_PD; e <= X86_CORE_AMD_FLOPS_DP_SD; e++) {
        assert(m.code[e] == STATS_SENTINEL_OK || m.code[e] == STATS_SENTINEL_ROTATED_OUT);
        saw_pd |= m.code[e] == STATS_SENTINEL_OK;
      }
      assert(m.code[X86_CORE_CYCLES] != STATS_SENTINEL_PMU_CONTENDED);
    }
    assert(saw_pd);
    x86_core_perf_cleanup();
  }
  reset_fakes();
  printf("PASS gate_only_flop_total_members\n");
}

static void test_begin_fails_soft(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;

  /* Rome reads instructions + cycles; both name one counter, whose open fails: -1. */
  make_tree(1, 0);
  fake_sysfs_write(g_root, "devices/cpu/events/instructions", "event=0x76\n");
  reset_fakes();
  fake_perf_fail(0x76, -1);
  c = cfg();
  assert(x86_core_perf_begin(2, AMD_ROME, &c) == -1);
  assert(!x86_core_perf_ready() && perf_rotate_core() == NULL);
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_AUTO); /* nothing open: no effective mode */
  x86_core_perf_collect_cpu(0, &m);
  assert(!m.have[X86_CORE_CYCLES] && m.code[X86_CORE_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  reset_fakes();
  assert(x86_core_perf_begin(0, SAPPHIRE_RAPIDS, &c) == -1);
  fresh_root();
  assert(x86_core_perf_begin(2, SAPPHIRE_RAPIDS, &c) == -1);
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_AUTO);
  assert(g_fake_perf_n == 0);
  x86_core_perf_cleanup(); /* idempotent */
  x86_core_perf_cleanup();
}

static void test_event_names(void)
{
  int e;

  for (e = 0; e < X86_CORE_NEVENTS; e++)
    assert(x86_core_perf_event_name(e) != NULL && x86_core_perf_event_name(e)[0] != '\0');
  assert(strcmp(x86_core_perf_event_name(X86_CORE_CYCLES), "cycles") == 0);
  assert(strcmp(x86_core_perf_event_name(X86_CORE_FP_512B_SINGLE), "fp_512b_single") == 0);
  assert(strcmp(x86_core_perf_event_name(X86_CORE_AMD_FLOPS_DP_SD), "amd_flops_dp_sd") == 0);
  assert(x86_core_perf_event_name(X86_CORE_NEVENTS) == NULL);
  assert(x86_core_perf_event_name(-1) == NULL);
}

int main(void)
{
  fake_sysfs_init(g_root, sizeof(g_root));
  test_resolve_intel_server_rows();
  test_resolve_amd_rows();
  test_resolve_generic_only_classes();
  test_resolve_generic_fallback_and_missing_pmu();
  test_resolve_mode_auto();
  test_begin_opens_per_cpu_never_pinned();
  test_intel_reduced_wd_on_g3();
  test_intel_reduced_wd_off_g2();
  test_intel_full_wd_on_g2();
  test_intel_full_wd_off_fits();
  test_intel_ht_on_reduced_g4();
  test_zen4_fits_every_mode();
  test_zen5_wd_on_g2_cycles_rotate();
  test_zen5_wd_off_g2_dp_cogrouped();
  test_no_key_disabled_any_mode();
  test_verdict_line_rotated();
  test_full_raised_interval_opens_whole();
  test_amd_shared_counter_opened_once();
  test_failed_open_codes_logged_once();
  test_failed_group_leader();
  test_partial_cpu_failure();
  test_collect_scaled_lifetimes();
  test_sharing_intel_fixed_and_general();
  test_sharing_amd();
  test_sharing_unknown_class_no_solo();
  test_contention_reduced_gates_flop_events();
  test_contention_gates_rotated_out_members();
  test_contention_full_warns_without_gating();
  test_contention_self_rotation_is_not_contention();
  test_holder_enter_shrinks_budget_reopens();
  test_holder_stays_budget_stays();
  test_holder_gone_budget_restored();
  test_holder_overflow_no_replan();
  test_reopen_keeps_warn_gate_state();
  test_reopen_forces_header();
  test_forced_full_holder_data_loss_warn();
  test_gate_only_flop_total_members();
  test_begin_fails_soft();
  test_event_names();
  fake_sysfs_rm(g_root);
  printf("test_x86_core_perf passed\n");
  return 0;
}

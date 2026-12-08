/* x86_core_perf: per-class and per-mode event resolution, auto mode resolution, per-CPU opens,
 * sentinel codes, scaled lifetimes, the begin verdict line and D6 sharing sums on Intel / AMD,
 * driven through the fake sysfs tree and perf layer. Every test injects the NMI watchdog file,
 * the mux interval file and the timer tick, so no host value is read. */
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "monitor_log.h"
#include "test_fake_perf.h"
#include "x86_core_perf.h"

#define CPU_TYPE 4
#define SCALED_FORMAT (PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING)
#define INTEL_FULL_EVENTS 11   /* 3 architectural + 8 per-width FP_ARITH */
#define INTEL_REDUCED_EVENTS 8 /* 3 architectural + 0xc7 umasks 0x03, 0x04, 0x18, 0x60, 0x80 */
#define TICK_1MS 1000000LL
#define V_PREFIX "x86_core_perf: cpu_counter_mode="
#define V12_NEEDLE "general counters per CPU (row expects"

static char g_root[512];
static char g_dev[600];
static char g_wd[600];

static struct x86_core_perf_cfg cfg_mode(enum cpu_counter_mode mode)
{
  struct x86_core_perf_cfg c;

  memset(&c, 0, sizeof(c));
  c.devices_dir = g_dev;
  c.open_fn = fake_perf_open;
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
  assert(a->read_format == SCALED_FORMAT);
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
  char line[512];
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

static void test_resolve_intel_server_rows(void)
{
  static const processor_t classes[] = {SKYLAKE_X,       CASCADE_LAKE,   ICELAKE_SERVER,
                                        SAPPHIRE_RAPIDS, EMERALD_RAPIDS, GRANITE_RAPIDS};
  static const uint64_t fp[8] = {0x01c7, 0x02c7, 0x04c7, 0x08c7, 0x10c7, 0x20c7, 0x40c7, 0x80c7};
  static const int fit_masked[] = {X86_CORE_FP_SCALAR_DOUBLE, X86_CORE_FP_SCALAR_SINGLE,
                                   X86_CORE_FP_128B_SINGLE,   X86_CORE_FP_256B_DOUBLE,
                                   X86_CORE_FP_256B_SINGLE,   X86_CORE_FP_512B_DOUBLE};
  struct x86_core_perf_cfg c;
  struct perf_event_attr a[X86_CORE_NEVENTS];
  int ok[X86_CORE_NEVENTS];
  size_t k, j;
  int e;

  make_tree(0, 1);
  for (k = 0; k < sizeof(classes) / sizeof(classes[0]); k++) {
    /* full: 3 fixed events and the 8 per-width umasks; the combined umasks are masked. */
    c = cfg();
    assert(x86_core_perf_resolve(classes[k], &c, a, ok) == INTEL_FULL_EVENTS);
    assert_counting_attr(&a[X86_CORE_INSTRUCTIONS], CPU_TYPE, 0xc0);
    assert_counting_attr(&a[X86_CORE_CYCLES], CPU_TYPE, 0x3c);
    assert_counting_attr(&a[X86_CORE_REF_CYCLES], CPU_TYPE, 0x0300);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++) {
      assert(ok[e] == X86_CORE_EV_SELECTED);
      assert_counting_attr(&a[e], CPU_TYPE, fp[e - X86_CORE_FP_SCALAR_DOUBLE]);
    }
    assert(ok[X86_CORE_FP_1_FLOP] == X86_CORE_EV_MASKED);
    assert(ok[X86_CORE_FP_4_FLOPS] == X86_CORE_EV_MASKED);
    assert(ok[X86_CORE_FP_8_FLOPS] == X86_CORE_EV_MASKED);
    for (e = X86_CORE_AMD_RET_INSTR; e < X86_CORE_NEVENTS; e++)
      assert(ok[e] == X86_CORE_EV_ABSENT);

    /* reduced: 3 fixed + 0x03c7, 0x04c7, 0x18c7, 0x60c7, 0x80c7; the other six widths masked. */
    c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
    assert(x86_core_perf_resolve(classes[k], &c, a, ok) == INTEL_REDUCED_EVENTS);
    assert(ok[X86_CORE_INSTRUCTIONS] == X86_CORE_EV_SELECTED);
    assert(ok[X86_CORE_CYCLES] == X86_CORE_EV_SELECTED);
    assert(ok[X86_CORE_REF_CYCLES] == X86_CORE_EV_SELECTED);
    assert_counting_attr(&a[X86_CORE_FP_1_FLOP], CPU_TYPE, 0x03c7);
    assert_counting_attr(&a[X86_CORE_FP_128B_DOUBLE], CPU_TYPE, 0x04c7);
    assert_counting_attr(&a[X86_CORE_FP_4_FLOPS], CPU_TYPE, 0x18c7);
    assert_counting_attr(&a[X86_CORE_FP_8_FLOPS], CPU_TYPE, 0x60c7);
    assert_counting_attr(&a[X86_CORE_FP_512B_SINGLE], CPU_TYPE, 0x80c7);
    for (j = 0; j < sizeof(fit_masked) / sizeof(fit_masked[0]); j++)
      assert(ok[fit_masked[j]] == X86_CORE_EV_MASKED);
  }
}

static void test_resolve_amd_rows(void)
{
  struct x86_core_perf_cfg c;
  struct perf_event_attr a[X86_CORE_NEVENTS];
  int ok[X86_CORE_NEVENTS];
  int e, mode;

  /* Turin full: the kernel names ref-cycles, but no AMD class reads it. */
  make_tree(1, 1);
  c = cfg();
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
  /* Turin reduced: the double-precision pair is masked. */
  c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  assert(x86_core_perf_resolve(AMD_TURIN, &c, a, ok) == 4);
  assert(ok[X86_CORE_AMD_FLOPS] == X86_CORE_EV_SELECTED);
  assert(ok[X86_CORE_AMD_FLOPS_DP_PD] == X86_CORE_EV_MASKED);
  assert(ok[X86_CORE_AMD_FLOPS_DP_SD] == X86_CORE_EV_MASKED);

  /* Milan / Genoa: total FLOPs with umask 0xff, no precision split; reduced = full. */
  make_tree(1, 0);
  for (mode = CPU_COUNTER_MODE_REDUCED; mode <= CPU_COUNTER_MODE_FULL; mode++) {
    c = cfg_mode((enum cpu_counter_mode)mode);
    assert(x86_core_perf_resolve(AMD_MILAN, &c, a, ok) == 4);
    assert_counting_attr(&a[X86_CORE_AMD_FLOPS], CPU_TYPE, 0xff03);
    assert(ok[X86_CORE_AMD_FLOPS_DP_PD] == X86_CORE_EV_ABSENT);
    assert(ok[X86_CORE_AMD_FLOPS_DP_SD] == X86_CORE_EV_ABSENT);
    assert(ok[X86_CORE_REF_CYCLES] == X86_CORE_EV_ABSENT);
    assert(x86_core_perf_resolve(AMD_GENOA, &c, a, ok) == 4);
    assert_counting_attr(&a[X86_CORE_AMD_FLOPS], CPU_TYPE, 0xff03);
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
    assert(ok[X86_CORE_INSTRUCTIONS] && ok[X86_CORE_CYCLES] && ok[X86_CORE_REF_CYCLES]);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e < X86_CORE_NEVENTS; e++)
      assert(ok[e] == X86_CORE_EV_ABSENT);
  }
  make_tree(1, 1);
  assert(x86_core_perf_resolve(AMD_ROME, &c, a, ok) == 2); /* AMD: no ref-cycles */
  assert(ok[X86_CORE_INSTRUCTIONS] && ok[X86_CORE_CYCLES] && !ok[X86_CORE_REF_CYCLES]);
}

/* sysfs names win; an architectural event the kernel does not name (or names unparsably)
 * falls back to PERF_TYPE_HARDWARE with the same scaled, unpinned attr. */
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
  /* No cpu PMU (or no type file): -1. */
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

/* A1 / A2: auto = full only when the site raised the interval above one timer tick. */
static void test_resolve_mode_auto(void)
{
  const enum cpu_counter_mode RED = CPU_COUNTER_MODE_REDUCED, FULL = CPU_COUNTER_MODE_FULL;
  struct x86_core_perf_cfg c;

  make_tree(0, 1);
  check_resolve_mode("1\n", TICK_1MS, RED, 0);
  check_resolve_mode("4\n", TICK_1MS, FULL, 0);
  check_resolve_mode("10\n", TICK_1MS, FULL, 0);
  check_resolve_mode("1000\n", TICK_1MS, FULL, 0);
  check_resolve_mode("4\n", 4 * TICK_1MS, RED, 0);
  check_resolve_mode("1\n", 4 * TICK_1MS, RED, 0);
  check_resolve_mode("10\n", 4 * TICK_1MS, FULL, 0);
  check_resolve_mode("10\n", 10 * TICK_1MS, RED, 0);
  check_resolve_mode("100\n", 10 * TICK_1MS, FULL, 0);
  check_resolve_mode("3\n", 3333333LL, RED, 0); /* HZ=300: default 3 ms */
  check_resolve_mode("4\n", 3333333LL, FULL, 0);
  check_resolve_mode("2\n", 100000LL, FULL, 0); /* sub-ms tick: default 1 ms */
  /* Unreadable, unparsable or < 1 interval, or no tick: reduced and one warning. */
  check_resolve_mode(NULL, TICK_1MS, RED, 1);
  check_resolve_mode("abc\n", TICK_1MS, RED, 1);
  check_resolve_mode("0\n", TICK_1MS, RED, 1);
  check_resolve_mode("-5\n", TICK_1MS, RED, 1);
  check_resolve_mode("", TICK_1MS, RED, 1);
  check_resolve_mode("10 ms\n", TICK_1MS, RED, 1);
  check_resolve_mode("10\n", -1LL, RED, 1);
  /* Explicit modes come back unchanged without reading anything. */
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "1000\n");
  c = cfg_mode(RED);
  assert(x86_core_perf_resolve_mode(&c) == RED);
  c = cfg_mode(FULL);
  c.tick_ns = -1;
  assert(x86_core_perf_resolve_mode(&c) == FULL);
}

static void test_begin_opens_per_cpu_never_pinned(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  int i, cpu;

  make_tree(0, 1);
  fake_perf_reset();
  c = cfg();
  assert(x86_core_perf_begin(2, SAPPHIRE_RAPIDS, &c) == 0);
  assert(x86_core_perf_ready());
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_FULL);
  assert(g_fake_perf_n == 2 * INTEL_FULL_EVENTS);
  for (i = 0; i < g_fake_perf_n; i++) {
    assert(g_fake_perf_calls[i].pinned == 0 && g_fake_perf_calls[i].exclusive == 0);
    assert(g_fake_perf_calls[i].read_format == SCALED_FORMAT);
    assert(g_fake_perf_calls[i].type == CPU_TYPE);
  }
  for (cpu = 0; cpu < 2; cpu++) {
    assert(fake_perf_find(CPU_TYPE, 0x02c7, cpu) >= 0);
    assert(fake_perf_find(CPU_TYPE, 0x80c7, cpu) >= 0);
    assert(fake_perf_find(CPU_TYPE, 0x0300, cpu) >= 0);
    assert(fake_perf_find(CPU_TYPE, 0x03c7, cpu) < 0); /* reduced-only umask */
  }
  x86_core_perf_collect_cpu(1, &m);
  assert(m.have[X86_CORE_FP_SCALAR_SINGLE] && !m.have[X86_CORE_AMD_FLOPS]);
  assert(m.code[X86_CORE_AMD_FLOPS] == STATS_SENTINEL_NOT_PRESENT);
  assert(m.mode == CPU_COUNTER_MODE_FULL);
  assert(m.selected[X86_CORE_FP_SCALAR_SINGLE] && !m.selected[X86_CORE_FP_1_FLOP]);
  assert(m.code[X86_CORE_FP_1_FLOP] == STATS_SENTINEL_DISABLED);
  x86_core_perf_cleanup();
  for (i = 0; i < g_fake_perf_n; i++)
    assert(fake_perf_closed(i));
  assert(!x86_core_perf_ready());
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_AUTO);
  fake_perf_reset();
}

/* Per class and resolved mode: which events open, which are DISABLED, selected[] and mode. */
static void test_begin_mode_rows(void)
{
  static const int intel_reduced[] = {
      X86_CORE_INSTRUCTIONS,   X86_CORE_CYCLES,     X86_CORE_REF_CYCLES, X86_CORE_FP_1_FLOP,
      X86_CORE_FP_128B_DOUBLE, X86_CORE_FP_4_FLOPS, X86_CORE_FP_8_FLOPS, X86_CORE_FP_512B_SINGLE};
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  size_t k;
  int e, mode;

  /* Intel reduced: 8 events open per CPU, the six other widths DISABLED and not selected. */
  make_tree(0, 1);
  fake_perf_reset();
  c = cfg_mode(CPU_COUNTER_MODE_REDUCED);
  assert(x86_core_perf_begin(2, ICELAKE_SERVER, &c) == 0);
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_REDUCED);
  assert(g_fake_perf_n == 2 * INTEL_REDUCED_EVENTS);
  assert(fake_perf_find(CPU_TYPE, 0x03c7, 1) >= 0 && fake_perf_find(CPU_TYPE, 0x18c7, 1) >= 0);
  assert(fake_perf_find(CPU_TYPE, 0x60c7, 1) >= 0 && fake_perf_find(CPU_TYPE, 0x04c7, 1) >= 0);
  assert(fake_perf_find(CPU_TYPE, 0x01c7, 1) < 0 && fake_perf_find(CPU_TYPE, 0x40c7, 1) < 0);
  x86_core_perf_collect_cpu(1, &m);
  assert(m.mode == CPU_COUNTER_MODE_REDUCED);
  for (k = 0; k < sizeof(intel_reduced) / sizeof(intel_reduced[0]); k++)
    assert(m.selected[intel_reduced[k]] && m.have[intel_reduced[k]]);
  for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++) {
    if (e == X86_CORE_FP_128B_DOUBLE || e == X86_CORE_FP_512B_SINGLE)
      continue;
    assert(!m.selected[e] && !m.have[e] && m.code[e] == STATS_SENTINEL_DISABLED);
  }
  for (e = X86_CORE_AMD_RET_INSTR; e < X86_CORE_NEVENTS; e++)
    assert(!m.selected[e] && m.code[e] == STATS_SENTINEL_NOT_PRESENT);
  x86_core_perf_cleanup();

  /* A selected event whose open fails keeps its own code (EINVAL: NOT_PRESENT), stays selected. */
  fake_perf_reset();
  fake_perf_fail_errno(0x18c7, -1, EINVAL);
  assert(x86_core_perf_begin(1, ICELAKE_SERVER, &c) == 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.selected[X86_CORE_FP_4_FLOPS] && !m.have[X86_CORE_FP_4_FLOPS]);
  assert(m.code[X86_CORE_FP_4_FLOPS] == STATS_SENTINEL_NOT_PRESENT);
  x86_core_perf_cleanup();

  /* Zen5 reduced: instructions, cycles, 0x0f03; the DP pair DISABLED. Full: + the pair. */
  make_tree(1, 0);
  fake_perf_reset();
  assert(x86_core_perf_begin(1, AMD_TURIN, &c) == 0);
  assert(g_fake_perf_n == 3);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.selected[X86_CORE_AMD_FLOPS] && m.selected[X86_CORE_AMD_RET_INSTR]);
  assert(m.code[X86_CORE_AMD_FLOPS_DP_PD] == STATS_SENTINEL_DISABLED);
  assert(m.code[X86_CORE_AMD_FLOPS_DP_SD] == STATS_SENTINEL_DISABLED);
  assert(!m.selected[X86_CORE_AMD_FLOPS_DP_PD] && !m.selected[X86_CORE_AMD_FLOPS_DP_SD]);
  x86_core_perf_cleanup();
  fake_perf_reset();
  c = cfg();
  assert(x86_core_perf_begin(1, AMD_TURIN, &c) == 0);
  assert(g_fake_perf_n == 5);
  assert(fake_perf_find(CPU_TYPE, 0xaf03, 0) >= 0 && fake_perf_find(CPU_TYPE, 0x8f03, 0) >= 0);
  x86_core_perf_cleanup();

  /* Zen3 / Zen4: instructions, cycles, 0xff03 in either mode. */
  for (mode = CPU_COUNTER_MODE_REDUCED; mode <= CPU_COUNTER_MODE_FULL; mode++) {
    fake_perf_reset();
    c = cfg_mode((enum cpu_counter_mode)mode);
    assert(x86_core_perf_begin(1, AMD_GENOA, &c) == 0);
    assert(g_fake_perf_n == 3 && fake_perf_find(CPU_TYPE, 0xff03, 0) >= 0);
    x86_core_perf_cleanup();
  }

  /* auto: stock interval resolves to reduced at begin, a raised one to full. */
  make_tree(0, 1);
  fake_perf_reset();
  c = cfg_mode(CPU_COUNTER_MODE_AUTO);
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, &c) == 0);
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_REDUCED && g_fake_perf_n == INTEL_REDUCED_EVENTS);
  x86_core_perf_cleanup();
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "10\n");
  fake_perf_reset();
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, &c) == 0);
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_FULL && g_fake_perf_n == INTEL_FULL_EVENTS);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* Begins class @p proc on one CPU with watchdog @p wd and @p gp_counters, and checks the one
 * verdict line against @p want and the low-counter WARN count (DEBUG builds only). */
static void expect_verdict(processor_t proc, int amd, enum cpu_counter_mode mode, const char *wd,
                           unsigned int gp_counters, const char *want, int want_warns)
{
  struct x86_core_perf_cfg c;
  char line[512];
  FILE *f = tmpfile();
  int saved[2], warns;

  make_tree(amd, !amd);
  set_watchdog(wd);
  fake_perf_reset();
  c = cfg_mode(mode);
  c.gp_counters = gp_counters;
  assert(f != NULL);
  capture_logs(f, saved);
  assert(x86_core_perf_begin(1, proc, &c) == 0);
  release_logs(f, saved);
  assert(count_lines(f, V_PREFIX, line, sizeof(line)) == 1); /* one line per begin */
  warns = count_lines(f, V12_NEEDLE, NULL, 0);
  fclose(f);
  x86_core_perf_cleanup();
  fake_perf_reset();
  if (strcmp(line, want) != 0) {
    fprintf(stderr, "verdict line\n  got:  %s\n  want: %s\n", line, want);
    assert(0);
  }
#ifdef DEBUG
  assert(warns == want_warns);
#else
  (void)warns;
  (void)want_warns;
#endif
}

/* Verdict: the NMI watchdog holds Intel's fixed cycles counter (cycles takes a general slot)
 * and one AMD general counter; n_pmcs below the row's count lowers the counters (V12 WARN). */
static void test_begin_verdict_intel(void)
{
  const enum cpu_counter_mode RED = CPU_COUNTER_MODE_REDUCED, FULL = CPU_COUNTER_MODE_FULL;

  expect_verdict(SAPPHIRE_RAPIDS, 0, RED, "1\n", 0,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 6 general slots "
                 "needed, 8 counters, nmi_watchdog=1: fits",
                 0);
  expect_verdict(SAPPHIRE_RAPIDS, 0, FULL, "1\n", 0,
                 V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 9 general slots "
                          "needed, 8 counters, nmi_watchdog=1: will rotate",
                 0);
  expect_verdict(SAPPHIRE_RAPIDS, 0, FULL, "0\n", 0,
                 V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 8 general slots "
                          "needed, 8 counters, nmi_watchdog=0: fits",
                 0);
  /* Unreadable or unparsable watchdog: assumed on, logged unknown. */
  expect_verdict(ICELAKE_SERVER, 0, RED, NULL, 0,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 6 general slots "
                 "needed, 8 counters, nmi_watchdog=unknown: fits",
                 0);
  expect_verdict(ICELAKE_SERVER, 0, FULL, "garbage\n", 0,
                 V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 9 general slots "
                          "needed, 8 counters, nmi_watchdog=unknown: will rotate",
                 0);
  /* SKX / CLX with HT on (4 counters): reduced still rotates, one WARN; more counters than the row
   * are capped at the row. */
  expect_verdict(SKYLAKE_X, 0, RED, "1\n", 4,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 6 general slots "
                 "needed, 4 counters, nmi_watchdog=1: will rotate",
                 1);
  expect_verdict(CASCADE_LAKE, 0, RED, "0\n", 4,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 5 general slots "
                 "needed, 4 counters, nmi_watchdog=0: will rotate",
                 1);
  expect_verdict(SKYLAKE_X, 0, FULL, "1\n", 4,
                 V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 9 general slots "
                          "needed, 4 counters, nmi_watchdog=1: will rotate",
                 0);
  expect_verdict(SKYLAKE_X, 0, RED, "1\n", 16,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 6 general slots "
                 "needed, 8 counters, nmi_watchdog=1: fits",
                 0);
  /* EMR / GNR reduced rows are unverified on hardware; their full rows are verified. */
  expect_verdict(EMERALD_RAPIDS, 0, RED, "1\n", 8,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 6 general slots "
                 "needed, 8 counters, nmi_watchdog=1: fits, unverified on this class",
                 0);
  expect_verdict(GRANITE_RAPIDS, 0, RED, "1\n", 8,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 6 general slots "
                 "needed, 8 counters, nmi_watchdog=1: fits, unverified on this class",
                 0);
  expect_verdict(EMERALD_RAPIDS, 0, FULL, "0\n", 8,
                 V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 8 general slots "
                          "needed, 8 counters, nmi_watchdog=0: fits",
                 0);
}

/* AMD: every event is general, the FLOP event takes a pair, the watchdog holds one counter. */
static void test_begin_verdict_amd(void)
{
  const enum cpu_counter_mode RED = CPU_COUNTER_MODE_REDUCED, FULL = CPU_COUNTER_MODE_FULL;

  expect_verdict(AMD_TURIN, 1, FULL, "1\n", 6,
                 V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 8 general slots "
                          "needed, 6 counters, nmi_watchdog=1: will rotate",
                 0);
  expect_verdict(AMD_TURIN, 1, FULL, "0\n", 6,
                 V_PREFIX "full (requested full, interval 1 ms, default 1 ms), 8 general slots "
                          "needed, 6 counters, nmi_watchdog=0: will rotate",
                 0);
  expect_verdict(AMD_TURIN, 1, RED, "1\n", 6,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 4 general slots "
                 "needed, 6 counters, nmi_watchdog=1: fits",
                 0);
  expect_verdict(AMD_GENOA, 1, CPU_COUNTER_MODE_AUTO, "1\n", 6,
                 V_PREFIX "reduced (requested auto, interval 1 ms, default 1 ms), 4 general slots "
                          "needed, 6 counters, nmi_watchdog=1: fits",
                 0);
  /* 5 counters with the watchdog: 4 slots on 4 free still reduced. */
  expect_verdict(AMD_MILAN, 1, RED, "1\n", 5,
                 V_PREFIX
                 "reduced (requested reduced, interval 1 ms, default 1 ms), 4 general slots "
                 "needed, 5 counters, nmi_watchdog=1: fits",
                 0);
}

/* Begins SPR with @p cfg and returns the verdict line in @p line. */
static void begin_line(const struct x86_core_perf_cfg *c, char *line, size_t cap)
{
  FILE *f = tmpfile();
  int saved[2];

  assert(f != NULL);
  fake_perf_reset();
  capture_logs(f, saved);
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, c) == 0);
  release_logs(f, saved);
  assert(count_lines(f, V_PREFIX, line, cap) == 1);
  fclose(f);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* The verdict line reports the interval and the kernel default; unreadable ones say unknown. */
static void test_begin_line_interval(void)
{
  struct x86_core_perf_cfg c;
  char line[512];

  make_tree(0, 1);
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "10\n");
  c = cfg_mode(CPU_COUNTER_MODE_AUTO);
  c.tick_ns = 4 * TICK_1MS;
  begin_line(&c, line, sizeof(line));
  assert(strcmp(line, V_PREFIX "full (requested auto, interval 10 ms, default 4 ms), 8 general "
                               "slots needed, 8 counters, nmi_watchdog=0: fits") == 0);
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "abc\n");
  c.tick_ns = -1;
  begin_line(&c, line, sizeof(line));
  assert(strcmp(line,
                V_PREFIX "reduced (requested auto, interval unknown ms, default unknown ms), 5 "
                         "general slots needed, 8 counters, nmi_watchdog=0: fits") == 0);
}

/* AMD sysfs `instructions` is raw 0xc0, the same counter as amd_ret_instr: opened once, both
 * events report its reading and code. */
static void test_amd_shared_counter_opened_once(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  int ins;

  make_tree(1, 1);
  fake_perf_reset();
  c = cfg();
  assert(x86_core_perf_begin(2, AMD_TURIN, &c) == 0);
  assert(g_fake_perf_n == 2 * 5);
  ins = fake_perf_find(CPU_TYPE, 0xc0, 1);
  assert(ins >= 0);
  fake_perf_push(ins, 0, 0, 0);
  fake_perf_push(ins, 300, 900, 300);
  x86_core_perf_collect_cpu(1, &m);
  x86_core_perf_collect_cpu(1, &m);
  assert(m.have[X86_CORE_INSTRUCTIONS] && m.have[X86_CORE_AMD_RET_INSTR]);
  assert(m.life[X86_CORE_INSTRUCTIONS] == 900ULL && m.life[X86_CORE_AMD_RET_INSTR] == 900ULL);
  assert(m.code[X86_CORE_AMD_RET_INSTR] == STATS_SENTINEL_OK);
  assert(m.code[X86_CORE_AMD_FLOPS] == STATS_SENTINEL_READ_FAILED); /* nothing pushed */
  assert(!m.have[X86_CORE_REF_CYCLES] && m.code[X86_CORE_REF_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

static void begin_with_failed_open(int err, enum stats_sentinel want)
{
  struct x86_core_perf_cfg c = cfg();
  struct x86_core_counts m;
  FILE *f = tmpfile();
  int saved[2], cpu, logged;

  assert(f != NULL);
  fake_perf_reset();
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
  fake_perf_reset();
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

static void test_partial_cpu_failure(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;

  make_tree(1, 0);
  fake_perf_reset();
  fake_perf_fail_errno(0xff03, 1, EBUSY); /* FLOPs pair taken on CPU 1 only */
  c = cfg();
  assert(x86_core_perf_begin(2, AMD_GENOA, &c) == 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.have[X86_CORE_AMD_FLOPS]);
  x86_core_perf_collect_cpu(1, &m);
  assert(!m.have[X86_CORE_AMD_FLOPS] && m.code[X86_CORE_AMD_FLOPS] == STATS_SENTINEL_PMU_BUSY);
  assert(m.have[X86_CORE_CYCLES]);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* Seeds every open counter, then one tick: value 100 at 25% running scales to 400. */
static void test_collect_scaled_lifetimes(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;
  int i, e;

  make_tree(0, 1);
  fake_perf_reset();
  c = cfg();
  assert(x86_core_perf_begin(2, SAPPHIRE_RAPIDS, &c) == 0);
  for (i = 0; i < g_fake_perf_n; i++)
    fake_perf_push(i, 0, 0, 0);
  for (i = 0; i < g_fake_perf_n; i++)
    fake_perf_push(i, 100, 400, 100);
  x86_core_perf_collect_cpu(0, &m); /* seed */
  for (e = 0; e <= X86_CORE_FP_512B_SINGLE; e++)
    assert(m.code[e] == STATS_SENTINEL_OK && m.life[e] == 0);
  x86_core_perf_collect_cpu(0, &m);
  for (e = 0; e <= X86_CORE_FP_512B_SINGLE; e++)
    assert(m.have[e] && m.code[e] == STATS_SENTINEL_OK && m.life[e] == 400ULL);
  x86_core_perf_collect_cpu(1, &m);
  x86_core_perf_collect_cpu(1, &m);
  assert(m.life[X86_CORE_FP_512B_DOUBLE] == 400ULL);
  x86_core_perf_collect_cpu(9, &m); /* out of range */
  assert(!m.have_times && !m.have[X86_CORE_CYCLES] && !m.selected[X86_CORE_CYCLES]);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  x86_core_perf_collect_cpu(0, NULL);
  x86_core_perf_cleanup();
  x86_core_perf_collect_cpu(0, &m); /* not ready */
  assert(!m.have_times && m.code[X86_CORE_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  fake_perf_reset();
}

/* Seeds every open counter, then one tick of 1000 ns enabled: events whose config is in
 * @p fixed run @p fixed_run ns, the rest @p gen_run ns. */
static void push_sharing_tick(const uint64_t *fixed, int nfixed, uint64_t fixed_run,
                              uint64_t gen_run)
{
  int i, k;

  for (i = 0; i < g_fake_perf_n; i++)
    fake_perf_push(i, 0, 0, 0);
  for (i = 0; i < g_fake_perf_n; i++) {
    int is_fixed = 0;

    for (k = 0; k < nfixed; k++)
      is_fixed |= g_fake_perf_calls[i].config == fixed[k];
    fake_perf_push(i, 10, 1000, is_fixed ? fixed_run : gen_run);
  }
}

/* One CPU of class @p proc in @p mode with watchdog @p wd: begin, seed (times stay 0), one
 * sharing tick into @p m. */
static void sharing_tick(processor_t proc, int amd, enum cpu_counter_mode mode, const char *wd,
                         const uint64_t *fixed, int nfixed, uint64_t fixed_run, uint64_t gen_run,
                         struct x86_core_counts *m)
{
  struct x86_core_perf_cfg c = cfg_mode(mode);

  make_tree(amd, !amd);
  set_watchdog(wd);
  fake_perf_reset();
  assert(x86_core_perf_begin(1, proc, &c) == 0);
  push_sharing_tick(fixed, nfixed, fixed_run, gen_run);
  x86_core_perf_collect_cpu(0, m);
  assert(m->have_times && m->pmu_enabled_ns == 0 && m->pmu_solo_ns == 0);
  x86_core_perf_collect_cpu(0, m);
}

/* Intel: instructions / ref-cycles run on fixed counters (share 1.0); cycles too unless the NMI
 * watchdog holds its fixed counter, then it is one more general slot. */
static void test_sharing_intel_fixed_and_general(void)
{
  static const uint64_t fixed3[3] = {0xc0, 0x3c, 0x0300};
  static const uint64_t fixed2[2] = {0xc0, 0x0300};
  struct x86_core_counts m;

  /* full, watchdog off: 8 general on 8 counters, share 1.0. */
  sharing_tick(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_FULL, "0\n", fixed3, 3, 1000, 1000, &m);
  assert(m.have_times && m.have_solo);
  assert(m.pmu_enabled_ns == 11000ULL && m.pmu_running_ns == 11000ULL);
  assert(m.pmu_solo_ns == 11000ULL);
  x86_core_perf_cleanup();
  /* full, watchdog on: cycles + 8 general = 9 slots on 8 counters, share 8/9. */
  sharing_tick(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_FULL, "1\n", fixed2, 2, 1000, 889, &m);
  assert(m.pmu_enabled_ns == 11000ULL);
  assert(m.pmu_running_ns == 2000ULL + 9 * 889);
  assert(m.pmu_solo_ns == 2000ULL + 8000ULL); /* 2 x 1000 + 9 x 1000 x 8/9 */
  x86_core_perf_cleanup();
  /* reduced, watchdog on: 6 slots on 8 counters, share 1.0. */
  sharing_tick(SAPPHIRE_RAPIDS, 0, CPU_COUNTER_MODE_REDUCED, "1\n", fixed2, 2, 1000, 1000, &m);
  assert(m.pmu_enabled_ns == 8000ULL && m.pmu_solo_ns == 8000ULL);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* AMD: every event is general, each event-0x03 FLOP counter takes an adjacent pair, and the
 * NMI watchdog holds one general counter. */
static void test_sharing_amd_pairs_count_twice(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;

  /* Turin full: 2 single + 3 paired = 8 slots on 6 - 1 = 5 free counters. */
  sharing_tick(AMD_TURIN, 1, CPU_COUNTER_MODE_FULL, "1\n", NULL, 0, 0, 625, &m);
  assert(m.have_solo && m.pmu_enabled_ns == 5000ULL); /* 5 counters (instructions shared) */
  assert(m.pmu_running_ns == 5ULL * 625);
  assert(m.pmu_solo_ns == 3125ULL); /* 5000 x 5/8 */
  x86_core_perf_cleanup();
  /* Watchdog off: 8 slots on 6. */
  sharing_tick(AMD_TURIN, 1, CPU_COUNTER_MODE_FULL, "0\n", NULL, 0, 0, 750, &m);
  assert(m.pmu_solo_ns == 3750ULL); /* 5000 x 6/8 */
  x86_core_perf_cleanup();
  /* Turin reduced and Milan: 4 slots on 5 free, share 1.0. */
  sharing_tick(AMD_TURIN, 1, CPU_COUNTER_MODE_REDUCED, "1\n", NULL, 0, 0, 1000, &m);
  assert(m.pmu_enabled_ns == 3000ULL && m.pmu_solo_ns == 3000ULL);
  x86_core_perf_cleanup();
  sharing_tick(AMD_MILAN, 1, CPU_COUNTER_MODE_FULL, "1\n", NULL, 0, 0, 1000, &m);
  assert(m.pmu_enabled_ns == 3000ULL && m.pmu_solo_ns == 3000ULL);
  x86_core_perf_cleanup();
  /* FLOP pair unavailable on every CPU: 2 single slots reduced, solo share 1.0. */
  make_tree(1, 0);
  fake_perf_reset();
  fake_perf_fail_errno(0xff03, -1, EBUSY);
  c = cfg();
  assert(x86_core_perf_begin(1, AMD_MILAN, &c) == 0);
  push_sharing_tick(NULL, 0, 0, 1000);
  x86_core_perf_collect_cpu(0, &m);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.pmu_enabled_ns == 2000ULL && m.pmu_solo_ns == 2000ULL && m.pmu_running_ns == 2000ULL);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* A class without a verified row has no known counter budget: times, but no solo baseline. */
static void test_sharing_unknown_class_no_solo(void)
{
  struct x86_core_counts m;

  sharing_tick(SIERRA_FOREST, 0, CPU_COUNTER_MODE_REDUCED, "1\n", NULL, 0, 0, 400, &m);
  assert(m.have_times && !m.have_solo);
  assert(m.pmu_enabled_ns == 3000ULL && m.pmu_running_ns == 1200ULL && m.pmu_solo_ns == 0);
  assert(m.code[X86_CORE_FP_1_FLOP] == STATS_SENTINEL_NOT_PRESENT && !m.have[X86_CORE_FP_1_FLOP]);
  assert(m.code[X86_CORE_FP_SCALAR_DOUBLE] == STATS_SENTINEL_NOT_PRESENT);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* Contention: cumulative {value, enabled, running} per fake fd, advanced one collect at a time. */
static uint64_t g_cum[FAKE_PERF_MAX][3];
static long long g_now_ns;

static long long fake_clock(void)
{
  return g_now_ns;
}

/* One collect: every fd gains 1000 ns enabled and 100 counts; events whose config is in @p fixed
 * run the whole time, the others @p gen_run ns; @p unscheduled (config, 0 = none) runs 0 ns. */
static void push_collect(const uint64_t *fixed, int nfixed, uint64_t gen_run, uint64_t unscheduled)
{
  int i, k;

  for (i = 0; i < g_fake_perf_n; i++) {
    uint64_t run = gen_run;

    for (k = 0; k < nfixed; k++)
      run = g_fake_perf_calls[i].config == fixed[k] ? 1000 : run;
    if (unscheduled != 0 && g_fake_perf_calls[i].config == unscheduled)
      run = 0;
    g_cum[i][0] += 100;
    g_cum[i][1] += 1000;
    g_cum[i][2] += run;
    fake_perf_push(i, g_cum[i][0], g_cum[i][1], g_cum[i][2]);
  }
}

/* SPR, one CPU, watchdog on (instructions and ref-cycles on fixed counters), window 3, hold 60 s
 * on the fake clock; the seeding read is pushed and collected. */
static void begin_contention_keep_tree(enum cpu_counter_mode mode)
{
  struct x86_core_perf_cfg c = cfg_mode(mode);
  struct x86_core_counts m;
  int i;

  fake_perf_reset();
  memset(g_cum, 0, sizeof(g_cum));
  g_now_ns = 0;
  pmu_contention_rate_reset_for_test();
  c.contention.window = 3;
  c.contention.hold_s = 60.0;
  c.contention.clock_ns = fake_clock;
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, &c) == 0);
  for (i = 0; i < g_fake_perf_n; i++)
    fake_perf_push(i, 0, 0, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE); /* seeding read: unmeasured */
}

static void begin_contention(enum cpu_counter_mode mode)
{
  make_tree(0, 1);
  set_watchdog("1\n");
  begin_contention_keep_tree(mode);
}

static const uint64_t g_spr_fixed[2] = {0xc0, 0x0300};

/* Codes of the reduced FLOP events and of instructions in @p m. */
static int flop_codes_are(const struct x86_core_counts *m, unsigned char code)
{
  static const int flop[] = {X86_CORE_FP_1_FLOP, X86_CORE_FP_128B_DOUBLE, X86_CORE_FP_4_FLOPS,
                             X86_CORE_FP_8_FLOPS, X86_CORE_FP_512B_SINGLE};
  size_t k;

  for (k = 0; k < sizeof(flop) / sizeof(flop[0]); k++)
    if (m->code[flop[k]] != code)
      return 0;
  return 1;
}

/* Reduced: an outside holder (general events at 24% running) gates the FLOP events from the
 * first measured collect (PMU_CONTENDED); instructions keep publishing; the lifetimes keep
 * growing; recovery after the hold publishes again (one ENTER, one LEAVE); collect opens and
 * closes nothing. */
static void test_contention_reduced_gates_flop_events(void)
{
  struct x86_core_counts m;
  unsigned long long last = 0;
  int n_open, i;

  begin_contention(CPU_COUNTER_MODE_REDUCED);
  n_open = g_fake_perf_n;
  push_collect(g_spr_fixed, 2, 240, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
  assert(m.code[X86_CORE_INSTRUCTIONS] == STATS_SENTINEL_OK);
  assert(m.code[X86_CORE_FP_SCALAR_DOUBLE] == STATS_SENTINEL_DISABLED);
  assert(x86_core_perf_contention_tick() == PMU_CONTENTION_ENTER);
  for (i = 0; i < 5; i++) {
    push_collect(g_spr_fixed, 2, 240, 0);
    x86_core_perf_collect_cpu(0, &m);
    assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
    assert(m.life[X86_CORE_FP_8_FLOPS] > last); /* the lifetime keeps the scaled estimate */
    last = m.life[X86_CORE_FP_8_FLOPS];
    assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  }
  /* A pinned holder: the event never ran this collect, so NOT_SCHEDULED, not PMU_CONTENDED. */
  push_collect(g_spr_fixed, 2, 240, 0x60c7);
  x86_core_perf_collect_cpu(0, &m);
  assert(m.code[X86_CORE_FP_8_FLOPS] == STATS_SENTINEL_NOT_SCHEDULED);
  assert(m.code[X86_CORE_FP_4_FLOPS] == STATS_SENTINEL_PMU_CONTENDED);
  x86_core_perf_contention_tick();
  /* Holder gone: still gated inside the hold, published again after it. */
  push_collect(g_spr_fixed, 2, 1000, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(flop_codes_are(&m, STATS_SENTINEL_PMU_CONTENDED));
  x86_core_perf_contention_tick();
  g_now_ns = 61LL * 1000000000LL;
  push_collect(g_spr_fixed, 2, 1000, 0);
  x86_core_perf_collect_cpu(0, &m);
  assert(flop_codes_are(&m, STATS_SENTINEL_OK));
  assert(m.life[X86_CORE_FP_8_FLOPS] >= last);
  assert(x86_core_perf_contention_tick() == PMU_CONTENTION_LEAVE);
  assert(g_fake_perf_n == n_open);
  for (i = 0; i < n_open; i++)
    assert(!fake_perf_closed(i));
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* Full (explicit, and auto with a raised interval): the same holder WARNs (ENTER) but never
 * gates. */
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
    push_collect(g_spr_fixed, 2, 200, 0);
    x86_core_perf_collect_cpu(0, &m);
    for (e = X86_CORE_FP_SCALAR_DOUBLE; e <= X86_CORE_FP_512B_SINGLE; e++)
      assert(m.code[e] == STATS_SENTINEL_OK);
    assert(x86_core_perf_contention_tick() == PMU_CONTENTION_ENTER);
    x86_core_perf_cleanup();
  }
  fake_perf_reset();
}

/* The monitor's own rotation (full: cycles + 8 general on 8 counters, share 8/9) is no contention:
 * running at the solo share neither WARNs nor gates; reduced with no holder neither. */
static void test_contention_self_rotation_is_not_contention(void)
{
  struct x86_core_counts m;
  int i;

  begin_contention(CPU_COUNTER_MODE_FULL);
  for (i = 0; i < 20; i++) {
    push_collect(g_spr_fixed, 2, 889, 0);
    x86_core_perf_collect_cpu(0, &m);
    assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  }
  x86_core_perf_cleanup();
  begin_contention(CPU_COUNTER_MODE_REDUCED);
  for (i = 0; i < 20; i++) {
    push_collect(g_spr_fixed, 2, 1000, 0);
    x86_core_perf_collect_cpu(0, &m);
    assert(flop_codes_are(&m, STATS_SENTINEL_OK));
    assert(x86_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  }
  x86_core_perf_cleanup();
  fake_perf_reset();
}

static void test_begin_fails_soft(void)
{
  struct x86_core_perf_cfg c;
  struct x86_core_counts m;

  /* Rome reads instructions + cycles; both name one counter, whose open fails: -1. */
  make_tree(1, 0);
  fake_sysfs_write(g_root, "devices/cpu/events/instructions", "event=0x76\n");
  fake_perf_reset();
  fake_perf_fail(0x76, -1);
  c = cfg();
  assert(x86_core_perf_begin(2, AMD_ROME, &c) == -1);
  assert(!x86_core_perf_ready());
  assert(x86_core_perf_mode() == CPU_COUNTER_MODE_AUTO); /* nothing open: no effective mode */
  x86_core_perf_collect_cpu(0, &m);
  assert(!m.have[X86_CORE_CYCLES] && m.code[X86_CORE_CYCLES] == STATS_SENTINEL_NOT_PRESENT);
  fake_perf_reset();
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
  assert(strcmp(x86_core_perf_event_name(X86_CORE_REF_CYCLES), "ref_cycles") == 0);
  assert(strcmp(x86_core_perf_event_name(X86_CORE_FP_512B_SINGLE), "fp_512b_single") == 0);
  assert(strcmp(x86_core_perf_event_name(X86_CORE_FP_1_FLOP), "fp_1_flop") == 0);
  assert(strcmp(x86_core_perf_event_name(X86_CORE_FP_4_FLOPS), "fp_4_flops") == 0);
  assert(strcmp(x86_core_perf_event_name(X86_CORE_FP_8_FLOPS), "fp_8_flops") == 0);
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
  test_begin_mode_rows();
  test_begin_verdict_intel();
  test_begin_verdict_amd();
  test_begin_line_interval();
  test_amd_shared_counter_opened_once();
  test_failed_open_codes_logged_once();
  test_partial_cpu_failure();
  test_collect_scaled_lifetimes();
  test_sharing_intel_fixed_and_general();
  test_sharing_amd_pairs_count_twice();
  test_sharing_unknown_class_no_solo();
  test_contention_reduced_gates_flop_events();
  test_contention_full_warns_without_gating();
  test_contention_self_rotation_is_not_contention();
  test_begin_fails_soft();
  test_event_names();
  fake_sysfs_rm(g_root);
  printf("test_x86_core_perf passed\n");
  return 0;
}

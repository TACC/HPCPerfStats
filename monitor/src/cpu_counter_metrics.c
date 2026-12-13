#include <stddef.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <time.h>
#include "stats.h"
#include "trace.h"
#include "cpuid.h"
#include "monitor_daemon.h"
#include "stats_text_format.h"
#include "perf_util_rotate.h"
#ifdef MONITOR_CPU_BACKEND_ARM
#include "cpu_counter_metrics_arm_state.h"
#include "cpu_counter_metrics_arm_publish.h"
#include "cpu_counter_metrics_arm_util.h"
#include "arm_core_perf.h"
#else
#include "amd_processor.h"
#include "cpu_counter_metrics_x86_publish.h"
#include "x86_core_perf.h"
#endif
#include "cpu_counter_metrics.h"

/* The contention settings in force (monitor_daemon conf keys, hold after its floor). */
static struct pmu_contention_cfg contention_cfg(void)
{
  struct pmu_contention_cfg cc;

  memset(&cc, 0, sizeof(cc));
  cc.window = pmu_contention_window;
  cc.threshold = pmu_contention_threshold;
  cc.hold_s = pmu_contention_hold_effective;
  return cc;
}

#ifdef MONITOR_CPU_BACKEND_ARM
/*
 * `arm` backend (aarch64 / Grace): util from /proc/stat jiffies over the daemon's own collect
 * interval, clock from cpufreq scaling_cur_freq (nominal chain fallback), and the measured core
 * counters (cycles, instructions, FP / SVE INT) from arm_core_perf (direct perf, scaled by
 * enabled/running; no third-party PMU library on aarch64). No DCGM: the embedded DCGM engine ran five 100-200 Hz timer
 * loops whatever the watch cadence. Socket power is host_power_socket.
 */
unsigned long long *g_arm_ctr0 = NULL;
unsigned long long *g_arm_ctr1 = NULL;
unsigned long long *g_arm_ctr2 = NULL;
unsigned long long *g_arm_ctr3 = NULL;
unsigned long long *g_arm_ctr4 = NULL;
unsigned long long *g_arm_ctr5 = NULL;
unsigned long long *g_arm_aperf = NULL;
unsigned long long *g_arm_mperf = NULL;
unsigned long long *g_arm_dram_bytes = NULL;

static int g_arm_ready = 0;
static int g_arm_ncpus = 0;
static struct arm_cpu_jifs *g_arm_jifs_prev = NULL;
static struct arm_cpu_jifs *g_arm_jifs_cur = NULL;
static int g_arm_stat_seeded = 0;
static FILE *g_arm_proc_stat = NULL;
static int *g_arm_freq_fd = NULL;
static double *g_arm_nominal_khz = NULL;
static long long g_arm_mono_prev_us = 0;

/* Every per-CPU u64 accumulator, so alloc / free / reset stay one loop. */
static unsigned long long **const g_arm_ctrs[] = {&g_arm_ctr0,  &g_arm_ctr1,  &g_arm_ctr2,
                                                  &g_arm_ctr3,  &g_arm_ctr4,  &g_arm_ctr5,
                                                  &g_arm_aperf, &g_arm_mperf, &g_arm_dram_bytes};
#define ARM_NCTRS (sizeof(g_arm_ctrs) / sizeof(g_arm_ctrs[0]))

static int arm_proc_stat_read_cpus(struct arm_cpu_jifs *out, int ncpus)
{
  char *line = NULL;
  size_t line_size = 0;
  int any = 0;

  if (ncpus <= 0 || out == NULL)
    return -1;
  memset(out, 0, (size_t)ncpus * sizeof(*out));
  if (g_arm_proc_stat == NULL) {
    g_arm_proc_stat = fopen("/proc/stat", "re");
    if (g_arm_proc_stat == NULL)
      return -1;
  }
  rewind(g_arm_proc_stat);
  clearerr(g_arm_proc_stat);
  while (getline(&line, &line_size, g_arm_proc_stat) >= 0) {
    struct arm_cpu_jifs j;
    int idcpu = arm_proc_stat_parse_cpu_line(line, &j);

    if (idcpu < 0 || idcpu >= ncpus)
      continue;
    out[idcpu] = j;
    any = 1;
  }
  free(line);
  return any ? 0 : -1;
}

static void arm_backend_cleanup(void)
{
  size_t k;
  int i;

  arm_core_perf_cleanup();
  for (k = 0; k < ARM_NCTRS; k++) {
    free(*g_arm_ctrs[k]);
    *g_arm_ctrs[k] = NULL;
  }
  if (g_arm_freq_fd != NULL) {
    for (i = 0; i < g_arm_ncpus; i++) {
      if (g_arm_freq_fd[i] >= 0)
        close(g_arm_freq_fd[i]);
    }
  }
  free(g_arm_freq_fd);
  g_arm_freq_fd = NULL;
  free(g_arm_nominal_khz);
  g_arm_nominal_khz = NULL;
  free(g_arm_jifs_prev);
  g_arm_jifs_prev = NULL;
  free(g_arm_jifs_cur);
  g_arm_jifs_cur = NULL;
  if (g_arm_proc_stat != NULL) {
    fclose(g_arm_proc_stat);
    g_arm_proc_stat = NULL;
  }
  g_arm_ncpus = 0;
  g_arm_stat_seeded = 0;
  g_arm_mono_prev_us = 0;
  g_arm_ready = 0;
}

/* Allocate accumulators and open one scaling_cur_freq fd per CPU (startup / SIGHUP only). */
static int arm_backend_alloc(int ncpus)
{
  size_t n = (size_t)ncpus;
  size_t k;
  int i;

  for (k = 0; k < ARM_NCTRS; k++) {
    *g_arm_ctrs[k] = (unsigned long long *)calloc(n, sizeof(unsigned long long));
    if (*g_arm_ctrs[k] == NULL)
      return -1;
  }
  g_arm_jifs_prev = (struct arm_cpu_jifs *)calloc(n, sizeof(*g_arm_jifs_prev));
  g_arm_jifs_cur = (struct arm_cpu_jifs *)calloc(n, sizeof(*g_arm_jifs_cur));
  g_arm_freq_fd = (int *)malloc(n * sizeof(*g_arm_freq_fd));
  g_arm_nominal_khz = (double *)calloc(n, sizeof(*g_arm_nominal_khz));
  if (g_arm_jifs_prev == NULL || g_arm_jifs_cur == NULL || g_arm_freq_fd == NULL ||
      g_arm_nominal_khz == NULL)
    return -1;
  g_arm_ncpus = ncpus;
  for (i = 0; i < ncpus; i++) {
    g_arm_freq_fd[i] = arm_cpu_freq_open(ARM_CPU_SYSFS_ROOT, i);
    g_arm_nominal_khz[i] = arm_cpu_nominal_freq_khz(ARM_CPU_SYSFS_ROOT, i);
  }
  return 0;
}

/* The core plan's G on each rotated host_cpu_hw key's schema option (G 1 clears it). */
static void publish_rotation_groups(struct stats_type *type)
{
  struct arm_core_plan plan;

  arm_core_perf_plan(&plan);
  publish_arm_rotation_groups(&type->st_schema, &plan);
}

static int arm_backend_begin(struct stats_type *type)
{
  struct arm_core_perf_cfg cfg;

  if (g_arm_ready)
    return 0;
  arm_backend_cleanup();
  if (nr_cpus <= 0 || arm_backend_alloc(nr_cpus) != 0) {
    ERROR("arm CPU backend allocation failed (nr_cpus=%d)\n", nr_cpus);
    arm_backend_cleanup();
    type->st_enabled = 0;
    return 0;
  }
  /* Fail-soft: without core counters the type keeps /proc/stat util and util x freq cycles. */
  memset(&cfg, 0, sizeof(cfg));
  cfg.mode = cpu_counter_mode;
  cfg.contention = contention_cfg();
  if (arm_core_perf_begin(nr_cpus, &cfg) != 0)
    TRACE("arm core perf unavailable; /proc/stat util only\n");
  publish_rotation_groups(type); /* also after a failed begin: G 1, every key's G cleared */
  g_arm_ready = 1;
  type->st_enabled = 1;
  return 0;
}

/* Wall interval since the previous collect (0 on the first tick). */
static long long arm_collect_delta_us(void)
{
  struct timespec mono;
  long long now_us, delta = 0;

  if (clock_gettime(CLOCK_MONOTONIC, &mono) != 0)
    return 0;
  now_us = (long long)mono.tv_sec * 1000000LL + (long long)mono.tv_nsec / 1000LL;
  if (g_arm_mono_prev_us > 0 && now_us > g_arm_mono_prev_us)
    delta = now_us - g_arm_mono_prev_us;
  g_arm_mono_prev_us = now_us;
  return delta;
}

static void arm_collect_cpu(struct stats *stats, int i, int proc_stat_ok, long long delta_us)
{
  struct arm_cpu_sample sample;

  memset(&sample, 0, sizeof(sample));
  /* Unreadable /proc/stat this tick (or first tick): util credits 0; the next tick reseeds. */
  if (proc_stat_ok && g_arm_stat_seeded)
    arm_cpu_sample_from_jiffy_diff(&sample, &g_arm_jifs_cur[i], &g_arm_jifs_prev[i]);
  sample.clock_khz = arm_cpu_freq_read_khz(g_arm_freq_fd[i]);
  if (sample.clock_khz <= 0.0)
    sample.clock_khz = g_arm_nominal_khz[i];
  arm_accumulate_from_util_sample(i, &sample, delta_us);
  publish_arm_cpu_stats(stats, i);
  if (arm_core_perf_ready()) {
    struct arm_core_counts counts;

    arm_core_perf_collect_cpu(i, &counts);
    publish_arm_measured_stats(stats, &counts);
  }
  /* What the arm backend did not set is not on this CPU: x86 PMC keys, or every measured key
   * when no core PMU opened. */
  stats_set_missing_all(stats, STATS_SENTINEL_NOT_PRESENT);
}
#else
/*
 * x86 backend (Intel / AMD): core counters from x86_core_perf (direct perf on the sysfs `cpu`
 * PMU, scaled by enabled/running, never pinned). Counters open in begin (startup / SIGHUP)
 * only; collect is one read per open fd. Fail soft: the type stays enabled and keys without a
 * counter emit their sentinel.
 */
static void x86_collect_cpu(struct stats *stats, int i, int is_amd)
{
  if (x86_core_perf_ready()) {
    struct x86_core_counts counts;

    x86_core_perf_collect_cpu(i, &counts);
    publish_x86_measured_stats(stats, &counts, is_amd);
  }
  /* What x86 did not set is not on this CPU: util / arm / dram_chan keys, the other vendor's
   * events, or every key when no core counter opened. */
  stats_set_missing_all(stats, STATS_SENTINEL_NOT_PRESENT);
}

/* The core plan's G on each rotated host_cpu_hw key's schema option (G 1 clears it). */
static void publish_rotation_groups(struct stats_type *type)
{
  struct x86_core_plan plan;

  x86_core_perf_plan(&plan);
  publish_x86_rotation_groups(&type->st_schema, &plan, amd_processor_is_epyc(processor));
}
#endif

/* Hands the stats header banner the effective cpu_counter_mode (n/a unless the core reader
 * resolved one), the configured one, and the core rotator's group count (1 without one). */
static void set_banner_mode(void)
{
#ifdef MONITOR_CPU_BACKEND_ARM
  enum cpu_counter_mode eff = arm_core_perf_mode();
#else
  enum cpu_counter_mode eff = x86_core_perf_mode();
#endif

  stats_format_set_cpu_counter_mode(eff == CPU_COUNTER_MODE_AUTO ? "n/a"
                                                                 : cpu_counter_mode_name(eff),
                                    cpu_counter_mode_name(cpu_counter_mode));
  stats_format_set_cpu_counter_rotated((unsigned int)perf_rotate_groups(perf_rotate_core()));
}

static int cpu_counter_metrics_begin(struct stats_type *type)
{
  int rc = 0;

#ifdef MONITOR_CPU_BACKEND_ARM
  rc = arm_backend_begin(type);
#else
  struct x86_core_perf_cfg cfg = {
      .mode = cpu_counter_mode,
      .gp_counters = n_pmcs > 0 ? (unsigned int)n_pmcs : 0,
      .contention = contention_cfg(),
  };

  x86_core_perf_cleanup();
  if (x86_core_perf_begin(nr_cpus, processor, &cfg) != 0)
    TRACE("x86 core perf unavailable; host_cpu_hw keys emit NOT_PRESENT\n");
  publish_rotation_groups(type);
#endif
  set_banner_mode();
  return rc;
}

/* After the contention tick: a holder re-plan changed G, so the schema options and the banner
 * follow it (the reader already asked for the stats header that carries them). */
static void follow_replan(struct stats_type *type, int replanned)
{
  if (!replanned)
    return;
  publish_rotation_groups(type);
  set_banner_mode();
}

static void cpu_counter_metrics_collect(struct stats_type *type)
{
  int i;

#ifdef MONITOR_CPU_BACKEND_ARM
  int proc_stat_ok;
  long long delta_us;

  if (!g_arm_ready)
    return;
  proc_stat_ok = (arm_proc_stat_read_cpus(g_arm_jifs_cur, g_arm_ncpus) == 0);
  delta_us = arm_collect_delta_us();
  for (i = 0; i < g_arm_ncpus && i < nr_cpus; i++) {
    char cpu[80];
    struct stats *stats;

    snprintf(cpu, sizeof(cpu), "%d", i);
    stats = get_current_stats(type, cpu);
    if (stats == NULL)
      continue;
    arm_collect_cpu(stats, i, proc_stat_ok, delta_us);
  }
  if (proc_stat_ok) {
    memcpy(g_arm_jifs_prev, g_arm_jifs_cur, (size_t)g_arm_ncpus * sizeof(*g_arm_jifs_prev));
    g_arm_stat_seeded = 1;
  }
  /* After every CPU is read, whatever each read returned; before the contention tick. */
  perf_rotate_step(perf_rotate_core());
  arm_core_perf_contention_tick();
  follow_replan(type, arm_core_perf_take_replan());
#else
  int is_amd = amd_processor_is_epyc(processor);

  for (i = 0; i < nr_cpus; i++) {
    char cpu[80];
    struct stats *stats;

    snprintf(cpu, sizeof(cpu), "%d", i);
    stats = get_current_stats(type, cpu);
    if (stats == NULL)
      continue;
    x86_collect_cpu(stats, i, is_amd);
  }
  /* After every CPU is read, whatever each read returned; before the contention tick. */
  perf_rotate_step(perf_rotate_core());
  x86_core_perf_contention_tick();
  follow_replan(type, x86_core_perf_take_replan());
#endif
}

/* Teardown (SIGHUP, shutdown): closes every counter fd and frees the per-CPU state, so the
 * next begin opens afresh and a type disabled on reload holds nothing. */
static void cpu_counter_metrics_end(struct stats_type *type)
{
  (void)type;
#ifdef MONITOR_CPU_BACKEND_ARM
  arm_backend_cleanup();
#else
  x86_core_perf_cleanup();
#endif
  set_banner_mode();
}

struct stats_type cpu_counter_metrics_stats_type = {
    .st_begin = &cpu_counter_metrics_begin,
    .st_collect = &cpu_counter_metrics_collect,
    .st_end = &cpu_counter_metrics_end,
#define X SCHEMA_DEF
    .st_schema_def = JOIN(CPU_COUNTER_METRICS_KEYS),
#undef X
    .st_name = CPU_COUNTER_METRICS_ST_NAME,
};

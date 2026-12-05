/* x86_core_perf - Intel / AMD core PMU reader for host_cpu_hw (direct perf, scaled).
 * Portable C: the unit tests drive it on every host through an injected sysfs tree and open
 * function. Raw rows are config = umask << 8 | event on the sysfs `cpu` PMU type; every code was
 * checked with perf against the kernel's named event (FLOP codes also against an exact GEMM
 * FLOP total) on that class before it entered a row. */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "monitor_log.h"
#include "stats_sentinel_debug.h"
#include "x86_core_perf.h"

#define X86_NMI_WATCHDOG_PATH "/proc/sys/kernel/nmi_watchdog"
#define X86_NS_PER_MS 1000000LL

/* Log names, indexed by enum x86_core_event. */
static const char *const g_event_names[X86_CORE_NEVENTS] = {
    "instructions",   "cycles",          "ref_cycles",     "fp_scalar_double", "fp_scalar_single",
    "fp_128b_double", "fp_128b_single",  "fp_256b_double", "fp_256b_single",   "fp_512b_double",
    "fp_512b_single", "fp_1_flop",       "fp_4_flops",     "fp_8_flops",       "amd_ret_instr",
    "amd_flops",      "amd_flops_dp_pd", "amd_flops_dp_sd"};

#define MODE_BIT(m) (1U << (m))
#define IN_FIT MODE_BIT(CPU_COUNTER_MODE_FIT)
#define IN_FULL MODE_BIT(CPU_COUNTER_MODE_FULL)

/* Architectural events X86_CORE_INSTRUCTIONS .. X86_CORE_REF_CYCLES: the kernel's sysfs alias
 * first, else the generic PERF_TYPE_HARDWARE id (same scaled read format, not pinned). */
#define X86_CORE_NGENERIC (X86_CORE_REF_CYCLES + 1)
static const struct {
  const char *sysfs;
  uint64_t hw;
} g_generic[X86_CORE_NGENERIC] = {
    {"instructions", PERF_COUNT_HW_INSTRUCTIONS},
    {"cpu-cycles", PERF_COUNT_HW_CPU_CYCLES},
    {"ref-cycles", PERF_COUNT_HW_REF_CPU_CYCLES},
};

/* Raw codes, mode sets and D6 counter budget of one CPU class. A class without a row reads only
 * the architectural events and has no solo baseline; a new class needs codes verified on it. The
 * fit set must fit the general counters minus the NMI watchdog without rotation. */
struct x86_core_row {
  unsigned int code[X86_CORE_NEVENTS];   /* umask << 8 | event; 0 = the class has no such event */
  unsigned char modes[X86_CORE_NEVENTS]; /* IN_FIT / IN_FULL; 0 = every mode */
  unsigned int gp_counters;              /* general-purpose counters per CPU */
  unsigned int pair_event;     /* event select the kernel schedules on an adjacent pair of general
                              counters; 0 = none */
  unsigned char generic_fixed; /* instructions / cycles / ref-cycles run on fixed counters */
  unsigned char ref_cycles;    /* the class has ref-cycles */
};

/* Skylake-SP through Granite Rapids: 8 general counters per CPU with HT off (every measured
 * node) plus fixed counters for instructions, cycles and ref-cycles. full: the 8 per-width
 * FP_ARITH umasks; fit: 0x04 and 0x80 plus the combined umasks 0x03 (1 FLOP), 0x18 (4) and
 * 0x60 (8), 5 general counters for the same FLOP total. */
static const struct x86_core_row g_intel_server = {
    .code =
        {
            [X86_CORE_FP_SCALAR_DOUBLE] = 0x01c7,
            [X86_CORE_FP_SCALAR_SINGLE] = 0x02c7,
            [X86_CORE_FP_128B_DOUBLE] = 0x04c7,
            [X86_CORE_FP_128B_SINGLE] = 0x08c7,
            [X86_CORE_FP_256B_DOUBLE] = 0x10c7,
            [X86_CORE_FP_256B_SINGLE] = 0x20c7,
            [X86_CORE_FP_512B_DOUBLE] = 0x40c7,
            [X86_CORE_FP_512B_SINGLE] = 0x80c7,
            [X86_CORE_FP_1_FLOP] = 0x03c7,
            [X86_CORE_FP_4_FLOPS] = 0x18c7,
            [X86_CORE_FP_8_FLOPS] = 0x60c7,
        },
    .modes =
        {
            [X86_CORE_FP_SCALAR_DOUBLE] = IN_FULL,
            [X86_CORE_FP_SCALAR_SINGLE] = IN_FULL,
            [X86_CORE_FP_128B_SINGLE] = IN_FULL,
            [X86_CORE_FP_256B_DOUBLE] = IN_FULL,
            [X86_CORE_FP_256B_SINGLE] = IN_FULL,
            [X86_CORE_FP_512B_DOUBLE] = IN_FULL,
            [X86_CORE_FP_1_FLOP] = IN_FIT,
            [X86_CORE_FP_4_FLOPS] = IN_FIT,
            [X86_CORE_FP_8_FLOPS] = IN_FIT,
        },
    .gp_counters = 8,
    .generic_fixed = 1,
    .ref_cycles = 1,
};

/* Zen3 / Zen4: 6 general counters, no fixed ones; event 0x03 (retired SSE/AVX FLOPs, umask
 * 0xff = every op type) needs a merged counter pair. */
static const struct x86_core_row g_amd_zen3_zen4 = {
    .code =
        {
            [X86_CORE_AMD_RET_INSTR] = 0x00c0,
            [X86_CORE_AMD_FLOPS] = 0xff03,
        },
    .gp_counters = 6,
    .pair_event = 0x03,
};

/* Zen5: event 0x03 op-type bits 3:0 (0x0f = all) combine with format bits 7:5 (0xa0 packed
 * double, 0x80 scalar double); single precision is the total minus double. The double pair is
 * full only: it would not fit the counters left beside the total. */
static const struct x86_core_row g_amd_zen5 = {
    .code =
        {
            [X86_CORE_AMD_RET_INSTR] = 0x00c0,
            [X86_CORE_AMD_FLOPS] = 0x0f03,
            [X86_CORE_AMD_FLOPS_DP_PD] = 0xaf03,
            [X86_CORE_AMD_FLOPS_DP_SD] = 0x8f03,
        },
    .modes =
        {
            [X86_CORE_AMD_FLOPS_DP_PD] = IN_FULL,
            [X86_CORE_AMD_FLOPS_DP_SD] = IN_FULL,
        },
    .gp_counters = 6,
    .pair_event = 0x03,
};

static const char *const g_class_names[] = {
    [AMD_ROME] = "amd_rome",
    [AMD_MILAN] = "amd_milan",
    [AMD_GENOA] = "amd_genoa",
    [AMD_TURIN] = "amd_turin",
    [NEHALEM] = "nehalem",
    [WESTMERE] = "westmere",
    [SKYLAKE] = "skylake",
    [SKYLAKE_X] = "skylake_x",
    [CASCADE_LAKE] = "cascade_lake",
    [ICELAKE_SERVER] = "icelake_server",
    [SAPPHIRE_RAPIDS] = "sapphire_rapids",
    [EMERALD_RAPIDS] = "emerald_rapids",
    [GRANITE_RAPIDS] = "granite_rapids",
    [SIERRA_FOREST] = "sierra_forest",
};

struct x86_core_slot {
  int fd;
  unsigned char open_code; /* enum stats_sentinel why fd < 0 */
  struct perf_prev prev;
  unsigned long long life;
};

/* Per-CPU D6 time lifetimes (ns) and the solo share of each open general counter slot. */
struct x86_core_cpu_times {
  unsigned long long enabled;
  unsigned long long running;
  double solo;
  double gp_share; /* min(1, gp_counters / open general slots); 0 without a row */
};

static struct x86_core_slot *g_slots;      /* ncpus x X86_CORE_NEVENTS */
static struct x86_core_cpu_times *g_times; /* ncpus */
/* General counters event e occupies: 0 on a fixed counter, 2 for the paired event, else 1. */
static unsigned char g_event_gp_slots[X86_CORE_NEVENTS];
/* 1 when event e is in the resolved mode's set (open or failed). */
static unsigned char g_selected[X86_CORE_NEVENTS];
static enum cpu_counter_mode g_mode;
/* 1 + the lower-indexed event with the same attr (AMD sysfs `instructions` is raw 0xc0) whose
 * counter event e shares instead of opening a second one; 0 = own fds. */
static unsigned char g_alias_of[X86_CORE_NEVENTS];
static int g_have_solo;
static int g_ncpus;
static int g_ready;

const char *x86_core_perf_event_name(int ev)
{
  return (ev >= 0 && ev < X86_CORE_NEVENTS) ? g_event_names[ev] : NULL;
}

static const char *class_name(processor_t proc)
{
  unsigned int i = (unsigned int)proc;

  return (i < sizeof(g_class_names) / sizeof(g_class_names[0]) && g_class_names[i] != NULL)
             ? g_class_names[i]
             : "unknown";
}

static const struct x86_core_row *class_row(processor_t proc)
{
  switch (proc) {
  case SKYLAKE_X:
  case CASCADE_LAKE:
  case ICELAKE_SERVER:
  case SAPPHIRE_RAPIDS:
  case EMERALD_RAPIDS:
  case GRANITE_RAPIDS:
    return &g_intel_server;
  case AMD_MILAN:
  case AMD_GENOA:
    return &g_amd_zen3_zen4;
  case AMD_TURIN:
    return &g_amd_zen5;
  default:
    return NULL;
  }
}

/* ref-cycles: as the row says; without a row, every non-AMD class (Genoa has no ref-cycles
 * and no AMD key reads it). */
static int class_has_ref_cycles(processor_t proc, const struct x86_core_row *row)
{
  if (row != NULL)
    return row->ref_cycles;
  switch (proc) {
  case AMD_ROME:
  case AMD_MILAN:
  case AMD_GENOA:
  case AMD_TURIN:
    return 0;
  default:
    return 1;
  }
}

static void cfg_defaults(const struct x86_core_perf_cfg *in, struct x86_core_perf_cfg *out)
{
  memset(out, 0, sizeof(*out));
  if (in != NULL)
    *out = *in;
  if (out->devices_dir == NULL)
    out->devices_dir = PERF_DEVICES_DIR;
  if (out->open_fn == NULL)
    out->open_fn = perf_open_cpu;
  if (out->nmi_watchdog_path == NULL)
    out->nmi_watchdog_path = X86_NMI_WATCHDOG_PATH;
}

/* <devices_dir>/cpu into @p pmu_dir and its PMU type. @return 0, or -1 without a `cpu` PMU. */
static int cpu_pmu(const struct x86_core_perf_cfg *c, char *pmu_dir, size_t cap, uint32_t *type)
{
  return (snprintf(pmu_dir, cap, "%s/cpu", c->devices_dir) >= (int)cap ||
          perf_pmu_type(pmu_dir, type) != 0)
             ? -1
             : 0;
}

/* A sysfs / procfs file holding one non-negative decimal ("1\n"). @return it, or -1 when the file
 * is unreadable or holds anything else. */
static long read_uint_file(const char *path)
{
  char buf[32], *end;
  FILE *f = fopen(path, "re");
  size_t n;
  long v;

  if (f == NULL)
    return -1;
  n = fread(buf, 1, sizeof(buf) - 1, f);
  fclose(f);
  buf[n] = '\0';
  if (buf[0] < '0' || buf[0] > '9')
    return -1;
  errno = 0;
  v = strtol(buf, &end, 10);
  return (errno == 0 && (*end == '\0' || strcmp(end, "\n") == 0)) ? v : -1;
}

/* The `cpu` PMU mux interval and the kernel default (one timer tick, at least 1 ms), in ms;
 * -1 when unknown. */
struct x86_mux {
  long interval_ms;
  long default_ms;
};

static struct x86_mux read_mux(const struct x86_core_perf_cfg *c)
{
  struct x86_mux m = {-1, -1};
  struct timespec res;
  long long tick = c->tick_ns;
  char path[512];

  if (snprintf(path, sizeof(path), "%s/cpu/perf_event_mux_interval_ms", c->devices_dir) <
      (int)sizeof(path))
    m.interval_ms = read_uint_file(path);
  if (m.interval_ms < 1)
    m.interval_ms = -1;
  if (tick == 0)
    tick = clock_getres(CLOCK_MONOTONIC_COARSE, &res) == 0
               ? (long long)res.tv_sec * 1000000000LL + res.tv_nsec
               : -1;
  if (tick > 0)
    m.default_ms = tick < X86_NS_PER_MS ? 1 : (long)(tick / X86_NS_PER_MS);
  return m;
}

enum cpu_counter_mode x86_core_perf_resolve_mode(const struct x86_core_perf_cfg *cfg)
{
  struct x86_core_perf_cfg c;
  struct x86_mux m;

  cfg_defaults(cfg, &c);
  if (c.mode == CPU_COUNTER_MODE_FIT || c.mode == CPU_COUNTER_MODE_FULL)
    return c.mode;
  m = read_mux(&c);
  if (m.interval_ms < 0 || m.default_ms < 0) {
    monitor_log_warn("x86_core_perf: cpu_counter_mode auto: cannot read "
                     "%s/cpu/perf_event_mux_interval_ms or the timer tick; using fit\n",
                     c.devices_dir);
    return CPU_COUNTER_MODE_FIT;
  }
  return m.interval_ms > m.default_ms ? CPU_COUNTER_MODE_FULL : CPU_COUNTER_MODE_FIT;
}

int x86_core_perf_resolve(processor_t proc, const struct x86_core_perf_cfg *cfg,
                          struct perf_event_attr attrs[X86_CORE_NEVENTS], int ok[X86_CORE_NEVENTS])
{
  struct x86_core_perf_cfg c;
  const struct x86_core_row *row = class_row(proc);
  uint32_t type = 0;
  unsigned int mode_bit;
  char pmu_dir[512];
  int e, n = 0;

  if (attrs == NULL || ok == NULL)
    return -1;
  cfg_defaults(cfg, &c);
  memset(ok, 0, sizeof(ok[0]) * X86_CORE_NEVENTS);
  if (cpu_pmu(&c, pmu_dir, sizeof(pmu_dir), &type) != 0)
    return -1;
  mode_bit = MODE_BIT(x86_core_perf_resolve_mode(&c));
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    if (e < X86_CORE_NGENERIC) {
      if (e == X86_CORE_REF_CYCLES && !class_has_ref_cycles(proc, row))
        continue;
      if (perf_attr_from_sysfs(pmu_dir, g_generic[e].sysfs, &attrs[e]) != 0)
        perf_attr_raw(&attrs[e], PERF_TYPE_HARDWARE, g_generic[e].hw);
      ok[e] = X86_CORE_EV_SELECTED;
    } else if (row != NULL && row->code[e] != 0) {
      ok[e] = (row->modes[e] == 0 || (row->modes[e] & mode_bit) != 0) ? X86_CORE_EV_SELECTED
                                                                      : X86_CORE_EV_MASKED;
      perf_attr_raw(&attrs[e], type, row->code[e]);
    }
    n += ok[e] == X86_CORE_EV_SELECTED;
  }
  return n;
}

void x86_core_perf_cleanup(void)
{
  int i;

  for (i = 0; g_slots != NULL && i < g_ncpus * X86_CORE_NEVENTS; i++) {
    if (g_slots[i].fd >= 0)
      close(g_slots[i].fd);
  }
  free(g_slots);
  free(g_times);
  g_slots = NULL;
  g_times = NULL;
  g_have_solo = 0;
  g_mode = CPU_COUNTER_MODE_AUTO;
  memset(g_event_gp_slots, 0, sizeof(g_event_gp_slots));
  memset(g_selected, 0, sizeof(g_selected));
  memset(g_alias_of, 0, sizeof(g_alias_of));
  g_ncpus = 0;
  g_ready = 0;
}

/* Opens event @p e on every CPU; one log line when any CPU fails. @return CPUs opened. */
static int open_event_all_cpus(const struct x86_core_perf_cfg *c, int e,
                               const struct perf_event_attr *attr)
{
  int cpu, opened = 0, first_errno = 0;

  for (cpu = 0; cpu < g_ncpus; cpu++) {
    struct x86_core_slot *s = &g_slots[cpu * X86_CORE_NEVENTS + e];

    errno = 0;
    s->fd = STATS_FAULT("perf_open", g_event_names[e], &errno) ? -1 : c->open_fn(attr, cpu);
    if (s->fd >= 0) {
      opened++;
      continue;
    }
    if (first_errno == 0)
      first_errno = errno != 0 ? errno : EINVAL;
    s->open_code = (unsigned char)perf_open_sentinel(errno != 0 ? errno : EINVAL);
  }
  if (opened < g_ncpus)
    monitor_log_warn("x86_core_perf: %s open failed on %d of %d CPU(s) (%s); key emits its "
                     "sentinel there\n",
                     g_event_names[e], g_ncpus - opened, g_ncpus, strerror(first_errno));
  return opened;
}

/* 1 + the lower-indexed resolved event with the same type and config as @p e, or 0. */
static int same_attr_as(const struct perf_event_attr attrs[X86_CORE_NEVENTS],
                        const int ok[X86_CORE_NEVENTS], int e)
{
  int j;

  for (j = 0; j < e; j++) {
    if (ok[j] == X86_CORE_EV_SELECTED && attrs[j].type == attrs[e].type &&
        attrs[j].config == attrs[e].config)
      return j + 1;
  }
  return 0;
}

/* General counters event @p e costs (D6): none on a fixed counter (Intel cycles needs a general
 * one while the NMI watchdog holds its fixed counter), two for the paired event. */
static unsigned char event_gp_slots(const struct x86_core_row *row, int e, int watchdog)
{
  if (row == NULL)
    return 1;
  if (e < X86_CORE_NGENERIC)
    return (row->generic_fixed && !(watchdog && e == X86_CORE_CYCLES)) ? 0 : 1;
  return (row->pair_event != 0 && (row->code[e] & 0xffU) == row->pair_event) ? 2 : 1;
}

/* D6 solo baseline per CPU: the share each general slot gets with only the monitor on the PMU
 * (the kernel rotates the open general events over the @p free counters). */
static void init_solo_shares(const struct x86_core_row *row, unsigned int free)
{
  int cpu, e;

  g_have_solo = row != NULL && free > 0;
  for (cpu = 0; cpu < g_ncpus; cpu++) {
    unsigned int n_slots = 0;

    for (e = 0; e < X86_CORE_NEVENTS; e++) {
      if (g_slots[cpu * X86_CORE_NEVENTS + e].fd >= 0)
        n_slots += g_event_gp_slots[e];
    }
    g_times[cpu].gp_share = (!g_have_solo || n_slots == 0)
                                ? 0.0
                                : (n_slots <= free ? 1.0 : (double)free / (double)n_slots);
  }
}

/* What begin found: open events, the general slots they need and the counters free for them. */
struct x86_budget {
  int n_events;
  int watchdog;          /* nmi_watchdog value, -1 unreadable (assumed on) */
  unsigned int needed;   /* general slots of the events open on any CPU */
  unsigned int counters; /* general counters per CPU: the row's, capped by cfg gp_counters */
  unsigned int free;     /* counters minus the one the watchdog holds off Intel */
};

/* Opens every selected event on every CPU (masked ones get DISABLED) and sums the budget. */
static struct x86_budget open_selected(const struct x86_core_perf_cfg *c,
                                       const struct x86_core_row *row,
                                       const struct perf_event_attr attrs[X86_CORE_NEVENTS],
                                       const int ok[X86_CORE_NEVENTS])
{
  struct x86_budget b = {0, read_uint_file(c->nmi_watchdog_path), 0, 0, 0};
  int wd_on = b.watchdog != 0;
  int e, cpu;

  b.counters = row != NULL ? row->gp_counters : 0;
  if (c->gp_counters != 0 && (b.counters == 0 || c->gp_counters < b.counters))
    b.counters = c->gp_counters;
  b.free = b.counters - ((wd_on && b.counters > 0 && (row == NULL || !row->generic_fixed)) ? 1 : 0);
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    g_selected[e] = ok[e] == X86_CORE_EV_SELECTED;
    if (ok[e] == X86_CORE_EV_MASKED)
      for (cpu = 0; cpu < g_ncpus; cpu++)
        g_slots[cpu * X86_CORE_NEVENTS + e].open_code = STATS_SENTINEL_DISABLED;
    if (!g_selected[e] || (g_alias_of[e] = (unsigned char)same_attr_as(attrs, ok, e)) != 0)
      continue;
    g_event_gp_slots[e] = event_gp_slots(row, e, wd_on);
    if (open_event_all_cpus(c, e, &attrs[e]) > 0) {
      b.n_events++;
      b.needed += g_event_gp_slots[e];
    }
  }
  return b;
}

/* The one begin verdict line, and the warning when fit still rotates on a CPU with fewer
 * counters than its row. */
static void log_verdict(const struct x86_core_perf_cfg *c, processor_t proc,
                        const struct x86_core_row *row, const struct x86_budget *b)
{
  struct x86_mux m = read_mux(c);
  char interval[24] = "unknown", dflt[24] = "unknown", wd[24] = "unknown";
  int fits = b->needed <= b->free;

  if (m.interval_ms >= 0)
    snprintf(interval, sizeof(interval), "%ld", m.interval_ms);
  if (m.default_ms >= 0)
    snprintf(dflt, sizeof(dflt), "%ld", m.default_ms);
  if (b->watchdog >= 0)
    snprintf(wd, sizeof(wd), "%d", b->watchdog != 0);
  monitor_log_info(
      "x86_core_perf: cpu_counter_mode=%s (requested %s, interval %s ms, default %s "
      "ms), %u general slots needed, %u counters, nmi_watchdog=%s: %s%s\n",
      cpu_counter_mode_name(g_mode), cpu_counter_mode_name(c->mode), interval, dflt, b->needed,
      b->counters, wd, fits ? "fits" : "will rotate",
      (g_mode == CPU_COUNTER_MODE_FIT && (proc == EMERALD_RAPIDS || proc == GRANITE_RAPIDS))
          ? ", unverified on this class"
          : "");
  if (g_mode == CPU_COUNTER_MODE_FIT && !fits && row != NULL && b->counters < row->gp_counters)
    monitor_log_warn("x86_core_perf: %u general counters per CPU (row expects %u: hyperthreading "
                     "on or a VM): cpu_counter_mode fit needs %u; the kernel will rotate counters "
                     "and the node spends extra CPU on interrupts\n",
                     b->counters, row->gp_counters, b->needed);
}

int x86_core_perf_begin(int ncpus, processor_t proc, const struct x86_core_perf_cfg *cfg)
{
  struct x86_core_perf_cfg c, resolved;
  struct perf_event_attr attrs[X86_CORE_NEVENTS];
  struct x86_budget b;
  int ok[X86_CORE_NEVENTS];
  const struct x86_core_row *row = class_row(proc);
  uint32_t type = 0;
  char pmu_dir[512];
  int i;

  x86_core_perf_cleanup();
  cfg_defaults(cfg, &c);
  if (ncpus <= 0 || cpu_pmu(&c, pmu_dir, sizeof(pmu_dir), &type) != 0) {
    monitor_log_warn("x86_core_perf: no cpu PMU under %s; host_cpu_hw keeps /proc/stat util "
                     "only\n",
                     c.devices_dir);
    return -1;
  }
  resolved = c;
  resolved.mode = x86_core_perf_resolve_mode(&c);
  if (x86_core_perf_resolve(proc, &resolved, attrs, ok) < 0)
    return -1;
  if (row == NULL)
    monitor_log_info("x86_core_perf: no verified raw-event row for class %s; only the "
                     "architectural events are read, other core keys emit NOT_PRESENT\n",
                     class_name(proc));
  g_slots = (struct x86_core_slot *)calloc((size_t)ncpus * X86_CORE_NEVENTS, sizeof(*g_slots));
  g_times = (struct x86_core_cpu_times *)calloc((size_t)ncpus, sizeof(*g_times));
  if (g_slots == NULL || g_times == NULL) {
    x86_core_perf_cleanup();
    return -1;
  }
  g_ncpus = ncpus;
  for (i = 0; i < ncpus * X86_CORE_NEVENTS; i++) {
    g_slots[i].fd = -1;
    g_slots[i].open_code = STATS_SENTINEL_NOT_PRESENT; /* no row and no sysfs name */
  }
  b = open_selected(&c, row, attrs, ok);
  if (b.n_events == 0) {
    x86_core_perf_cleanup();
    return -1;
  }
  g_mode = resolved.mode;
  init_solo_shares(row, b.free);
  monitor_log_info("x86_core_perf: %d core counters open on %d CPU(s), class %s (scaled by "
                   "enabled/running%s)\n",
                   b.n_events, ncpus, class_name(proc),
                   g_have_solo ? "" : "; unknown counter budget: no solo baseline");
  log_verdict(&c, proc, row, &b);
  g_ready = 1;
  return 0;
}

int x86_core_perf_ready(void)
{
  return g_ready;
}

enum cpu_counter_mode x86_core_perf_mode(void)
{
  return g_ready ? g_mode : CPU_COUNTER_MODE_AUTO;
}

void x86_core_perf_collect_cpu(int cpu, struct x86_core_counts *out)
{
  struct x86_core_cpu_times *t;
  int e;

  if (out == NULL)
    return;
  memset(out, 0, sizeof(*out));
  memset(out->code, STATS_SENTINEL_NOT_PRESENT, sizeof(out->code));
  if (!g_ready || cpu < 0 || cpu >= g_ncpus)
    return;
  t = &g_times[cpu];
  memcpy(out->selected, g_selected, sizeof(out->selected));
  out->mode = (unsigned char)g_mode;
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    struct x86_core_slot *s = &g_slots[cpu * X86_CORE_NEVENTS + e];
    struct perf_times dt;
    double delta = 0.0;
    enum stats_sentinel st;

    if (g_alias_of[e] != 0) { /* the source event was read earlier in this loop */
      int src = g_alias_of[e] - 1;

      out->life[e] = out->life[src];
      out->have[e] = out->have[src];
      out->code[e] = out->code[src];
      continue;
    }
    if (s->fd < 0) {
      out->code[e] = s->open_code;
      continue;
    }
    /* life only grows: a failed read keeps prev, so the next delta spans the gap. */
    if (perf_read_scaled(s->fd, &s->prev, &delta, &dt, &st) == 0 && delta > 0.0)
      s->life += (unsigned long long)(delta + 0.5);
    out->code[e] = (unsigned char)st;
    t->enabled += dt.enabled;
    t->running += dt.running;
    t->solo += (double)dt.enabled * (g_event_gp_slots[e] == 0 ? 1.0 : t->gp_share);
    out->life[e] = s->life;
    out->have[e] = 1;
    out->have_times = 1;
  }
  out->pmu_enabled_ns = t->enabled;
  out->pmu_running_ns = t->running;
  out->have_solo = (unsigned char)(out->have_times && g_have_solo);
  out->pmu_solo_ns = out->have_solo ? (unsigned long long)(t->solo + 0.5) : 0ULL;
}

/* arm_core_perf - Grace / aarch64 core PMU reader for host_cpu_hw (direct perf, scaled), opening
 * and reading every resolved event through the rotation helper (perf_util_rotate). Portable C
 * (no #ifdef aarch64): the daemon links it only on the `arm` backend, while the unit tests drive
 * it on every host through an injected sysfs tree and perf calls. */
#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "arm_core_perf.h"
#include "monitor_log.h"
#include "stats_sentinel_debug.h"
#include "stats_text_format.h"

#define ARM_CORE_MIDR_PATH "/sys/devices/system/cpu/cpu0/regs/identification/midr_el1"
#define ARM_CORE_CPUINFO_PATH "/proc/cpuinfo"
#define ARM_CORE_PMU_PREFIX "armv8_pmuv3"
#define ARM_CORE_MIDR_IMPLEMENTER(m) (((m) >> 24) & 0xffULL)
#define ARM_CORE_MIDR_PART(m) (((m) >> 4) & 0xfffULL)
/* Composite id of FP_FIXED + FP_SCALE (arm_est_flops): one rotation group when they fit. */
#define ARM_CORE_FLOP_COMPOSITE 1

/* sysfs names, indexed by enum arm_core_event (kernel armv8 PMU event aliases). */
static const char *const g_event_names[ARM_CORE_NEVENTS] = {
    "cpu_cycles",        "inst_retired",      "fp_dp_spec",
    "fp_sp_spec",        "fp_hp_spec",        "fp_fixed_ops_spec",
    "fp_scale_ops_spec", "ase_sve_int8_spec", "ase_sve_int16_spec"};

/* Architectural CPU_CYCLES: the kernel places it on the dedicated cycle counter (PMCCNTR). */
#define ARM_CORE_CPU_CYCLES_EVENT 0x11ULL

/* Raw codes used when the kernel does not name an event (finding #8: Grace names only
 * cpu_cycles / inst_retired). 0 = no code. gp_counters = general-purpose event counters per core
 * besides the cycle counter (D6 solo baseline, rotation budget); 0 = unknown. A new core needs a
 * row verified on that hardware. */
struct arm_core_midr_row {
  unsigned int implementer;
  unsigned int part;
  unsigned int code[ARM_CORE_NEVENTS];
  unsigned int gp_counters;
};

static const struct arm_core_midr_row g_midr_rows[] = {
    /* Arm Neoverse V2 (NVIDIA Grace, MIDR 0x410fd4f0); perf r<code>.
     * 6 general counters: canary finding #18, 12 general events ran exactly 50% with no other
     * PMU user on both Vista nodes. */
    {0x41, 0xd4f, {0, 0, 0x801C, 0x8018, 0x8014, 0x80C1, 0x80C0, 0x80E3, 0x80E7}, 6},
};

/* Per CPU and event, [cpu * ARM_CORE_NEVENTS + e]. */
struct arm_core_slot {
  unsigned long long life;
  unsigned char open;     /* the event's fd opened on this CPU */
  unsigned char measured; /* read OK on this CPU since begin */
};

/* Per-CPU D6 time lifetimes (ns). */
struct arm_core_cpu_times {
  unsigned long long enabled;
  unsigned long long running;
  double solo;
};

static struct arm_core_slot *g_slots;      /* ncpus x ARM_CORE_NEVENTS */
static struct arm_core_cpu_times *g_times; /* ncpus */
static struct perf_rotate *g_rot;
static struct perf_event_attr g_attrs[ARM_CORE_NEVENTS]; /* resolved attrs (open hook) */
static int g_rot_idx[ARM_CORE_NEVENTS];    /* rotator index of the event; -1 unresolved */
static int g_rot_n;                        /* events the rotator holds */
static int g_group_of[ARM_CORE_NEVENTS];   /* group, or PERF_ROTATE_ALWAYS_ON */
static int g_open_errno[ARM_CORE_NEVENTS]; /* first failed open's errno */
static unsigned char g_open_any[ARM_CORE_NEVENTS];
static unsigned char g_on_cycle_counter[ARM_CORE_NEVENTS];
static perf_group_open_fn g_open;
static int g_groups = 1;
/* Begin's plan, restored when the holder scan finds no holder left. */
static int g_begin_group_of[ARM_CORE_NEVENTS];
static int g_begin_groups = 1;
static unsigned int g_gp_counters; /* general counters of the MIDR row; 0 unknown */
static enum cpu_counter_mode g_mode;
static struct pmu_contention *g_contention; /* per-CPU verdict; NULL without a solo baseline */
static int g_have_solo;
/* A holder re-plan reopened the groups: the next collect reads nothing (READ_FAILED, the next
 * read spans the gap); cpu_counter_metrics republishes the schema G once. */
static int g_skip_read;
static int g_replanned;
static int g_ncpus;
static int g_ready;

const char *arm_core_perf_event_name(int ev)
{
  return (ev >= 0 && ev < ARM_CORE_NEVENTS) ? g_event_names[ev] : NULL;
}

/* "CPU implementer\t: 0x41" -> 0x41; -1 when @p line is not @p key. */
static long cpuinfo_field(const char *line, const char *key)
{
  const char *colon;
  char *end = NULL;
  long v;

  if (strncmp(line, key, strlen(key)) != 0 || (colon = strchr(line, ':')) == NULL)
    return -1;
  v = strtol(colon + 1, &end, 0);
  return (end == colon + 1) ? -1 : v;
}

static int midr_from_cpuinfo(const char *path, unsigned long long *midr)
{
  char line[256];
  long impl = -1, part = -1;
  FILE *f = fopen(path, "re");

  if (f == NULL)
    return -1;
  while ((impl < 0 || part < 0) && fgets(line, sizeof(line), f) != NULL) {
    if (impl < 0)
      impl = cpuinfo_field(line, "CPU implementer");
    if (part < 0)
      part = cpuinfo_field(line, "CPU part");
  }
  fclose(f);
  if (impl < 0 || part < 0)
    return -1;
  *midr = ((unsigned long long)impl << 24) | ((unsigned long long)part << 4);
  return 0;
}

int arm_core_perf_read_midr(const char *midr_path, const char *cpuinfo_path,
                            unsigned long long *midr)
{
  char buf[64];
  char *end = NULL;
  FILE *f;

  if (midr == NULL)
    return -1;
  f = (midr_path != NULL) ? fopen(midr_path, "re") : NULL;
  if (f != NULL) {
    int ok = fgets(buf, sizeof(buf), f) != NULL;

    fclose(f);
    if (ok) {
      *midr = strtoull(buf, &end, 0);
      if (end != buf)
        return 0;
    }
  }
  return (cpuinfo_path != NULL) ? midr_from_cpuinfo(cpuinfo_path, midr) : -1;
}

static const struct arm_core_midr_row *midr_row(unsigned long long midr)
{
  size_t i;

  for (i = 0; i < sizeof(g_midr_rows) / sizeof(g_midr_rows[0]); i++) {
    if (ARM_CORE_MIDR_IMPLEMENTER(midr) == g_midr_rows[i].implementer &&
        ARM_CORE_MIDR_PART(midr) == g_midr_rows[i].part)
      return &g_midr_rows[i];
  }
  return NULL;
}

/* Lowest-named armv8_pmuv3* PMU under @p devices_dir (armv8_pmuv3_0 on Grace). */
static int find_core_pmu(const char *devices_dir, char *out, size_t cap)
{
  DIR *d = opendir(devices_dir);
  struct dirent *de;
  int found = 0;

  if (d == NULL)
    return -1;
  while ((de = readdir(d)) != NULL) {
    if (strncmp(de->d_name, ARM_CORE_PMU_PREFIX, strlen(ARM_CORE_PMU_PREFIX)) != 0)
      continue;
    if (found && strcmp(de->d_name, strrchr(out, '/') + 1) >= 0)
      continue;
    if (snprintf(out, cap, "%s/%s", devices_dir, de->d_name) < (int)cap)
      found = 1;
  }
  closedir(d);
  return found ? 0 : -1;
}

static void cfg_defaults(const struct arm_core_perf_cfg *in, struct arm_core_perf_cfg *out)
{
  memset(out, 0, sizeof(*out));
  if (in != NULL)
    *out = *in;
  if (out->devices_dir == NULL)
    out->devices_dir = PERF_DEVICES_DIR;
  if (out->midr_path == NULL)
    out->midr_path = ARM_CORE_MIDR_PATH;
  if (out->cpuinfo_path == NULL)
    out->cpuinfo_path = ARM_CORE_CPUINFO_PATH;
  if (out->open_fn == NULL)
    out->open_fn = perf_group_open_cpu;
}

int arm_core_perf_resolve(const struct arm_core_perf_cfg *cfg,
                          struct perf_event_attr attrs[ARM_CORE_NEVENTS], int ok[ARM_CORE_NEVENTS],
                          unsigned long long *midr_out)
{
  struct arm_core_perf_cfg c;
  const struct arm_core_midr_row *row;
  uint32_t type = 0;
  int have_type;
  unsigned long long midr = 0;
  char pmu_dir[512];
  int e, n = 0;

  if (attrs == NULL || ok == NULL)
    return -1;
  cfg_defaults(cfg, &c);
  memset(ok, 0, sizeof(ok[0]) * ARM_CORE_NEVENTS);
  if (midr_out != NULL)
    *midr_out = 0;
  if (find_core_pmu(c.devices_dir, pmu_dir, sizeof(pmu_dir)) != 0)
    return -1;
  have_type = (perf_pmu_type(pmu_dir, &type) == 0); /* raw codes go on this PMU type */
  if (arm_core_perf_read_midr(c.midr_path, c.cpuinfo_path, &midr) != 0)
    midr = 0;
  if (midr_out != NULL)
    *midr_out = midr;
  row = midr_row(midr);
  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    if (perf_attr_from_sysfs(pmu_dir, g_event_names[e], &attrs[e]) == 0)
      ok[e] = 1;
    else if (row != NULL && row->code[e] != 0 && have_type) {
      perf_attr_raw(&attrs[e], type, row->code[e]);
      ok[e] = 1;
    }
    n += ok[e];
  }
  return n;
}

void arm_core_perf_cleanup(void)
{
  int e;

  perf_rotate_close(g_rot); /* also unregisters it as the core rotator */
  free(g_slots);
  free(g_times);
  pmu_contention_free(g_contention);
  g_rot = NULL;
  g_slots = NULL;
  g_times = NULL;
  g_contention = NULL;
  g_open = NULL;
  g_groups = 1;
  g_begin_groups = 1;
  g_rot_n = 0;
  g_gp_counters = 0;
  g_mode = CPU_COUNTER_MODE_AUTO;
  g_have_solo = 0;
  g_skip_read = 0;
  g_replanned = 0;
  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    g_rot_idx[e] = -1;
    g_group_of[e] = PERF_ROTATE_ALWAYS_ON;
    g_open_errno[e] = 0;
  }
  memset(g_open_any, 0, sizeof(g_open_any));
  memset(g_on_cycle_counter, 0, sizeof(g_on_cycle_counter));
  g_ncpus = 0;
  g_ready = 0;
}

/* Logs which events are unavailable on this core (once per begin, not per CPU). */
static void log_unresolved(const int ok[ARM_CORE_NEVENTS], unsigned long long midr)
{
  int e;

  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    if (!ok[e])
      monitor_log_info("arm_core_perf: %s not named in sysfs and no raw-code row for MIDR "
                       "0x%llx; key emits NOT_PRESENT\n",
                       g_event_names[e], midr);
  }
}

/* The resolved event whose attr the rotator opens (type and config identify it), or -1. */
static int event_of_attr(const struct perf_event_attr *attr)
{
  int e;

  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    if (g_rot_idx[e] >= 0 && g_attrs[e].type == attr->type && g_attrs[e].config == attr->config)
      return e;
  return -1;
}

/* The rotator's open hook: the perf_open fault point (subject: event name), then the configured
 * open. Records which events opened on which CPU (every open and reopen) and each event's first
 * open errno. */
static int arm_rotate_open(const struct perf_event_attr *attr, int cpu, int group_fd)
{
  int e = event_of_attr(attr);
  int fd;

  errno = 0;
  fd = (e >= 0 && STATS_FAULT("perf_open", g_event_names[e], &errno)) ? -1
                                                                      : g_open(attr, cpu, group_fd);
  if (fd < 0 && errno == 0)
    errno = EINVAL;
  if (e < 0 || cpu < 0 || cpu >= g_ncpus)
    return fd;
  g_slots[cpu * ARM_CORE_NEVENTS + e].open = fd >= 0;
  if (fd < 0 && g_open_errno[e] == 0)
    g_open_errno[e] = errno;
  return fd;
}

/* The armv8_pmuv3 PMU's mux interval and the kernel default, in ms (-1 unknown). */
static struct perf_mux core_mux(const struct arm_core_perf_cfg *c)
{
  char pmu_dir[512];

  return perf_read_mux(
      find_core_pmu(c->devices_dir, pmu_dir, sizeof(pmu_dir)) == 0 ? pmu_dir : NULL, c->tick_ns);
}

enum cpu_counter_mode arm_core_perf_resolve_mode(const struct arm_core_perf_cfg *cfg)
{
  struct arm_core_perf_cfg c;
  struct perf_mux m;

  cfg_defaults(cfg, &c);
  if (c.mode == CPU_COUNTER_MODE_REDUCED || c.mode == CPU_COUNTER_MODE_FULL)
    return c.mode;
  m = core_mux(&c);
  if (m.interval_ms < 0 || m.default_ms < 0)
    monitor_log_warn("arm_core_perf: cpu_counter_mode auto: cannot read the " ARM_CORE_PMU_PREFIX
                     " perf_event_mux_interval_ms under %s or the timer tick; using reduced\n",
                     c.devices_dir);
  return cpu_counter_mode_auto_resolve(m.interval_ms, m.default_ms);
}

/* Always-on sets a plan tries, widest first: the mode's (cycles and instructions, plus FP_FIXED /
 * FP_SCALE in reduced), then cycles and instructions, then cycles alone (its own counter). */
enum { ARM_AO_MODE, ARM_AO_CYC_INS, ARM_AO_CYC, ARM_AO_LEVELS };

static int always_on_at(int e, int level)
{
  if (e == ARM_CORE_CYC || (e == ARM_CORE_INS && level != ARM_AO_CYC))
    return 1;
  return level == ARM_AO_MODE && g_mode == CPU_COUNTER_MODE_REDUCED && arm_core_event_in_reduced(e);
}

/* Self-rotation plan of the @p ok events on @p counters general counters into @p group_of
 * (PERF_ROTATE_ALWAYS_ON for every event unless the set rotates), trying the first @p levels
 * always-on sets: the others in groups that each fit the counters left, FP_FIXED and FP_SCALE
 * together when they fit. @return G (1: the set fits), or -1 when no tried set leaves room. */
static int plan_partition(const int ok[ARM_CORE_NEVENTS], unsigned int counters, int levels,
                          int group_of[ARM_CORE_NEVENTS])
{
  struct perf_rotate_event ev[ARM_CORE_NEVENTS];
  int idx[ARM_CORE_NEVENTS], grp[ARM_CORE_NEVENTS];
  size_t n = 0, i;
  int e, g = -1, level;

  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    group_of[e] = PERF_ROTATE_ALWAYS_ON;
  for (level = 0; level < levels && g < 1; level++) {
    for (n = 0, e = 0; e < ARM_CORE_NEVENTS; e++) {
      if (!ok[e])
        continue;
      ev[n].slots = g_on_cycle_counter[e] ? 0U : 1U;
      ev[n].composite =
          (e == ARM_CORE_FP_FIXED || e == ARM_CORE_FP_SCALE) ? ARM_CORE_FLOP_COMPOSITE : 0;
      ev[n].always_on = always_on_at(e, level);
      idx[n++] = e;
    }
    g = perf_rotate_partition(ev, n, counters, grp);
  }
  for (i = 0; g > 1 && i < n; i++)
    group_of[idx[i]] = grp[i];
  return g;
}

/* 1 when the full mode opens the whole set because the site raised the mux interval. */
static int full_raised(const struct perf_mux *m)
{
  return g_mode == CPU_COUNTER_MODE_FULL &&
         cpu_counter_mode_auto_resolve(m->interval_ms, m->default_ms) == CPU_COUNTER_MODE_FULL;
}

/* Plans the resolved events for the resolved mode into g_group_of (plan_partition with the
 * mode's always-on set). The whole set stays always on in full with a mux interval above the
 * default (explicit full reads it too), on a core whose counter count is unknown, when the
 * resolved set fits the counters (G 1), and when the always-on events alone overflow the
 * counters.
 * @return G. */
static int plan_groups(const int ok[ARM_CORE_NEVENTS], const struct perf_mux *m,
                       unsigned int gp_counters)
{
  int g;

  if (gp_counters == 0 || full_raised(m))
    return 1;
  g = plan_partition(ok, gp_counters, 1, g_group_of);
  if (g < 1)
    monitor_log_warn("arm_core_perf: the always-on events do not leave a general counter of %u "
                     "free; the whole set stays always on and the kernel multiplexes it\n",
                     gp_counters);
  return g < 2 ? 1 : g;
}

/* Opens the resolved events on every CPU through the rotator (g_group_of plan) and registers it
 * as the core rotator. @return 0, or -1 when the rotator could not be built. */
static int open_planned(const struct arm_core_perf_cfg *c,
                        const struct perf_event_attr attrs[ARM_CORE_NEVENTS],
                        const int ok[ARM_CORE_NEVENTS])
{
  const struct perf_rotate_hooks hooks = {arm_rotate_open, c->ioctl_fn, c->now_ns};
  struct perf_event_attr sub[ARM_CORE_NEVENTS];
  int grp[ARM_CORE_NEVENTS];
  int *cpus;
  int e, cpu, n = 0;

  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    if (!ok[e])
      continue;
    g_attrs[e] = sub[n] = attrs[e];
    grp[n] = g_group_of[e];
    g_rot_idx[e] = n++;
  }
  cpus = (int *)malloc((size_t)g_ncpus * sizeof(*cpus));
  if (n == 0 || cpus == NULL) {
    free(cpus);
    return -1;
  }
  for (cpu = 0; cpu < g_ncpus; cpu++)
    cpus[cpu] = cpu;
  g_open = c->open_fn;
  g_rot_n = n;
  g_rot = perf_rotate_open(sub, grp, (size_t)n, g_groups, cpus, g_ncpus, &hooks);
  free(cpus);
  if (g_rot == NULL)
    return -1;
  perf_rotate_set_core(g_rot);
  return 0;
}

/* One line per event that failed to open on some CPU (not per CPU). @return events open on any
 * CPU; *n_gp gets the general events among them (the cycle event has its own counter). */
static int log_open_failures(int *n_gp)
{
  int e, cpu, n_events = 0;

  *n_gp = 0;
  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    int opened = 0;

    if (g_rot_idx[e] < 0)
      continue;
    for (cpu = 0; cpu < g_ncpus; cpu++)
      opened += g_slots[cpu * ARM_CORE_NEVENTS + e].open;
    g_open_any[e] = opened > 0;
    n_events += g_open_any[e];
    *n_gp += g_open_any[e] && !g_on_cycle_counter[e];
    if (opened < g_ncpus)
      monitor_log_warn("arm_core_perf: %s open failed on %d of %d CPU(s) (%s); key emits its "
                       "sentinel there\n",
                       g_event_names[e], g_ncpus - opened, g_ncpus, strerror(g_open_errno[e]));
  }
  return n_events;
}

/* The one begin verdict line: mode, mux interval, the open general events always on and rotated
 * against the core's counters, and the plan: fits (no rotation), rotated <G>, or opened (the
 * whole set on the kernel's multiplexing: a raised interval or an unknown counter count). */
static void log_verdict(const struct arm_core_perf_cfg *c, const struct perf_mux *m,
                        unsigned int gp_counters)
{
  char interval[24] = "unknown", dflt[24] = "unknown", counters[24] = "unknown", plan[32];
  int e, n_on = 0, n_rot = 0;

  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    if (!g_open_any[e] || g_on_cycle_counter[e])
      continue;
    if (g_group_of[e] == PERF_ROTATE_ALWAYS_ON)
      n_on++;
    else
      n_rot++;
  }
  if (m->interval_ms >= 0)
    snprintf(interval, sizeof(interval), "%ld", m->interval_ms);
  if (m->default_ms >= 0)
    snprintf(dflt, sizeof(dflt), "%ld", m->default_ms);
  if (gp_counters > 0)
    snprintf(counters, sizeof(counters), "%u", gp_counters);
  if (g_groups > 1)
    snprintf(plan, sizeof(plan), "rotated %d", g_groups);
  else
    snprintf(plan, sizeof(plan), "%s",
             gp_counters > 0 && (unsigned int)n_on <= gp_counters ? "fits" : "opened");
  monitor_log_info("arm_core_perf: cpu_counter_mode=%s (requested %s, interval %s ms, default %s "
                   "ms), %d general events (%d always on, %d rotated), %s counters: %s\n",
                   cpu_counter_mode_name(g_mode), cpu_counter_mode_name(c->mode), interval, dflt,
                   n_on + n_rot, n_on, n_rot, counters, plan);
}

/* Holder budget re-plan (pmu_contention_replan_fn): the partition for @p counters general
 * counters (begin's plan when they are all free; else the mode's always-on set, then cycles and
 * instructions, then cycles alone, whichever first leaves room). A changed partition reopens the
 * rotator (seeded, restarted at group 0), makes the next collect read nothing and asks for a
 * stats header so the banner and schema show the new G. */
static int arm_replan(unsigned int counters)
{
  int ok[ARM_CORE_NEVENTS], group_of[ARM_CORE_NEVENTS], grp[ARM_CORE_NEVENTS];
  int e, g;

  if (counters >= g_gp_counters) {
    memcpy(group_of, g_begin_group_of, sizeof(group_of));
    g = g_begin_groups;
  } else {
    for (e = 0; e < ARM_CORE_NEVENTS; e++)
      ok[e] = g_rot_idx[e] >= 0;
    g = plan_partition(ok, counters, ARM_AO_LEVELS, group_of);
    if (g < 1)
      return -1;
  }
  if (g == g_groups && memcmp(group_of, g_group_of, sizeof(group_of)) == 0)
    return 0;
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    if (g_rot_idx[e] >= 0)
      grp[g_rot_idx[e]] = group_of[e];
  if (perf_rotate_reopen(g_rot, grp, g) != 0)
    return -1;
  memcpy(g_group_of, group_of, sizeof(g_group_of));
  g_groups = g;
  g_skip_read = 1;
  g_replanned = 1;
  stats_format_request_header();
  monitor_log_info("arm_core_perf: core groups re-planned for %u general counters: %d group(s)\n",
                   counters, g);
  return 1;
}

/* Per-CPU contention state for the resolved mode, with the holder budget on the row's general
 * counters (reduced only: full keeps its plan beside any holder); none without a solo baseline. */
static void contention_begin(const struct arm_core_perf_cfg *c, const struct perf_mux *m)
{
  struct pmu_contention_cfg cc = c->contention;
  char note[256];

  if (!g_have_solo)
    return;
  pmu_contention_mode_note(g_mode, c->mode, m, note, sizeof(note));
  cc.gate = g_mode == CPU_COUNTER_MODE_REDUCED;
  cc.mode_note = note;
  cc.free_counters = g_gp_counters;
  cc.keep_plan = g_mode == CPU_COUNTER_MODE_FULL;
  cc.replan = arm_replan;
  g_contention = pmu_contention_new(g_ncpus, &cc);
}

int arm_core_perf_begin(int ncpus, const struct arm_core_perf_cfg *cfg)
{
  struct arm_core_perf_cfg c;
  struct perf_event_attr attrs[ARM_CORE_NEVENTS];
  struct perf_mux mux;
  int ok[ARM_CORE_NEVENTS];
  unsigned long long midr = 0;
  const struct arm_core_midr_row *row;
  int e, n_events, n_gp;

  arm_core_perf_cleanup();
  cfg_defaults(cfg, &c);
  if (ncpus <= 0 || arm_core_perf_resolve(&c, attrs, ok, &midr) < 0) {
    monitor_log_warn("arm_core_perf: no " ARM_CORE_PMU_PREFIX " PMU under %s; "
                     "host_cpu_hw keeps /proc/stat util only\n",
                     c.devices_dir);
    return -1;
  }
  log_unresolved(ok, midr);
  g_slots = (struct arm_core_slot *)calloc((size_t)ncpus * ARM_CORE_NEVENTS, sizeof(*g_slots));
  g_times = (struct arm_core_cpu_times *)calloc((size_t)ncpus, sizeof(*g_times));
  if (g_slots == NULL || g_times == NULL) {
    arm_core_perf_cleanup();
    return -1;
  }
  g_ncpus = ncpus;
  row = midr_row(midr);
  g_gp_counters = row != NULL ? row->gp_counters : 0;
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    g_on_cycle_counter[e] = ok[e] && attrs[e].config == ARM_CORE_CPU_CYCLES_EVENT;
  g_mode = arm_core_perf_resolve_mode(&c);
  mux = core_mux(&c);
  g_groups = plan_groups(ok, &mux, g_gp_counters);
  if (open_planned(&c, attrs, ok) != 0 || (n_events = log_open_failures(&n_gp)) == 0) {
    arm_core_perf_cleanup();
    return -1;
  }
  memcpy(g_begin_group_of, g_group_of, sizeof(g_begin_group_of));
  g_begin_groups = g_groups;
  g_have_solo = g_gp_counters > 0;
  monitor_log_info("arm_core_perf: %d of %d core events open on %d CPU(s), MIDR 0x%llx "
                   "(scaled by enabled/running; %u general counters%s)\n",
                   n_events, ARM_CORE_NEVENTS, ncpus, midr, g_gp_counters,
                   g_have_solo ? "" : ", unknown: no solo baseline");
  log_verdict(&c, &mux, g_gp_counters);
  contention_begin(&c, &mux);
  g_ready = 1;
  return 0;
}

int arm_core_perf_ready(void)
{
  return g_ready;
}

enum cpu_counter_mode arm_core_perf_mode(void)
{
  return g_ready ? g_mode : CPU_COUNTER_MODE_AUTO;
}

void arm_core_perf_plan(struct arm_core_plan *out)
{
  int e;

  if (out == NULL)
    return;
  out->groups = g_ready ? g_groups : 1;
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    out->group[e] = (g_ready && g_rot_idx[e] >= 0) ? g_group_of[e] : PERF_ROTATE_ALWAYS_ON;
}

/* The rotator's reading of CPU @p cpu, or READ_FAILED on every event in the collect right after
 * a holder re-plan reopened the groups (nothing read, so the next read spans the gap). */
static void read_cpu(int cpu, struct perf_rotate_sample *rs)
{
  int i;

  if (!g_skip_read) {
    perf_rotate_read_cpu(g_rot, cpu, rs);
    return;
  }
  memset(rs, 0, (size_t)g_rot_n * sizeof(*rs));
  for (i = 0; i < g_rot_n; i++)
    rs[i].status = STATS_SENTINEL_READ_FAILED;
}

/* Folds rotator sample @p r of event @p e into the CPU's times @p t and the contention inputs
 * @p cs: the cycle event runs all of its enabled time on its own counter; the other events feed
 * the verdict only while counting (always on or in the active group). */
static void take_times(int e, const struct perf_rotate_sample *r, struct arm_core_cpu_times *t,
                       struct pmu_contention_sample *cs)
{
  t->enabled += r->times.enabled;
  t->running += r->times.running;
  if (g_on_cycle_counter[e]) {
    t->solo += (double)r->times.enabled;
    return;
  }
  if (r->status == STATS_SENTINEL_ROTATED_OUT)
    return;
  cs->slots++;
  cs->gp_enabled += r->times.enabled;
  cs->gp_running += r->times.running;
  if (e == ARM_CORE_FP_FIXED || e == ARM_CORE_FP_SCALE) {
    cs->flop_enabled += r->times.enabled;
    cs->flop_running += r->times.running;
  }
}

void arm_core_perf_collect_cpu(int cpu, struct arm_core_counts *out)
{
  struct perf_rotate_sample rs[ARM_CORE_NEVENTS];
  struct arm_core_cpu_times *t;
  struct pmu_contention_sample cs;
  int e;

  if (out == NULL)
    return;
  memset(out, 0, sizeof(*out));
  memset(out->code, STATS_SENTINEL_NOT_PRESENT, sizeof(out->code));
  memset(out->group, PERF_ROTATE_ALWAYS_ON, sizeof(out->group));
  if (!g_ready || cpu < 0 || cpu >= g_ncpus)
    return;
  memset(&cs, 0, sizeof(cs));
  t = &g_times[cpu];
  read_cpu(cpu, rs);
  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    struct arm_core_slot *s = &g_slots[cpu * ARM_CORE_NEVENTS + e];
    const struct perf_rotate_sample *r;

    if (g_rot_idx[e] < 0)
      continue; /* unresolved: NOT_PRESENT */
    r = &rs[g_rot_idx[e]];
    out->code[e] = (unsigned char)r->status;
    if (!s->open)
      continue;
    /* life only grows, and keeps its last measured value while the group is rotated out. */
    if (r->status == STATS_SENTINEL_OK) {
      if (r->delta > 0.0)
        s->life += (unsigned long long)(r->delta + 0.5);
      s->measured = 1;
    }
    take_times(e, r, t, &cs);
    out->life[e] = s->life;
    out->have[e] = 1;
    out->measured[e] = s->measured;
    out->group[e] = (signed char)g_group_of[e];
    out->have_times = 1;
  }
  /* Solo share of the set counting now: the always-on and active-group general events on the
   * row's counters (1 for a fitting or self-rotated set). */
  cs.solo_share = g_have_solo ? pmu_contention_solo_share(cs.slots, g_gp_counters) : 0.0;
  t->solo += (double)cs.gp_enabled * cs.solo_share;
  /* Reduced and gated: FP_FIXED / FP_SCALE that read OK or are rotated out withhold the interval,
   * so arm_est_flops never bridges across it. */
  if (pmu_contention_feed(g_contention, cpu, &cs)) {
    for (e = ARM_CORE_FP_FIXED; e <= ARM_CORE_FP_SCALE; e++)
      if (out->have[e] &&
          (out->code[e] == STATS_SENTINEL_OK || out->code[e] == STATS_SENTINEL_ROTATED_OUT))
        out->code[e] = STATS_SENTINEL_PMU_CONTENDED;
  }
  out->pmu_enabled_ns = t->enabled;
  out->pmu_running_ns = t->running;
  out->have_solo = (unsigned char)(out->have_times && g_have_solo);
  out->pmu_solo_ns = out->have_solo ? (unsigned long long)(t->solo + 0.5) : 0ULL;
}

enum pmu_contention_change arm_core_perf_contention_tick(void)
{
  if (!g_ready)
    return PMU_CONTENTION_NONE;
  g_skip_read = 0; /* the post-reopen collect is over; a re-plan in this tick sets it again */
  return pmu_contention_tick(g_contention, "arm_core_perf");
}

int arm_core_perf_take_replan(void)
{
  int replanned = g_replanned;

  g_replanned = 0;
  return replanned;
}

/* x86_core_perf - Intel / AMD core PMU reader for host_cpu_hw (direct perf, scaled).
 * Portable C: the unit tests drive it on every host through an injected sysfs tree and perf
 * hooks. Raw rows are config = umask << 8 | event on the sysfs `cpu` PMU type; every code was
 * checked with perf against the kernel's named event (FLOP codes also against an exact GEMM
 * FLOP total) on that class before it entered a row. */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "monitor_log.h"
#include "perf_util_rotate.h"
#include "stats_sentinel_debug.h"
#include "stats_text_format.h"
#include "x86_core_perf.h"

#define X86_NMI_WATCHDOG_PATH "/proc/sys/kernel/nmi_watchdog"

/* Log names, indexed by enum x86_core_event. */
static const char *const g_event_names[X86_CORE_NEVENTS] = {
    "instructions",   "cycles",          "ref_cycles",     "fp_scalar_double", "fp_scalar_single",
    "fp_128b_double", "fp_128b_single",  "fp_256b_double", "fp_256b_single",   "fp_512b_double",
    "fp_512b_single", "fp_1_flop",       "fp_4_flops",     "fp_8_flops",       "amd_ret_instr",
    "amd_flops",      "amd_flops_dp_pd", "amd_flops_dp_sd"};

#define MODE_BIT(m) (1U << (m))
#define IN_REDUCED MODE_BIT(CPU_COUNTER_MODE_REDUCED)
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

/* Raw codes, FLOP-total sets and D6 counter budget of one CPU class. A class without a row reads
 * only the architectural events and has no solo baseline; a new class needs codes verified on
 * it. The reduced FLOP-total set is chosen to fit the general counters minus the NMI watchdog
 * beside cycles and instructions. */
struct x86_core_row {
  unsigned int code[X86_CORE_NEVENTS];   /* umask << 8 | event; 0 = the class has no such event */
  unsigned char modes[X86_CORE_NEVENTS]; /* FLOP events: the modes whose fp_ops_retired sums it,
                                            IN_REDUCED / IN_FULL; 0 = every mode */
  unsigned int gp_counters;              /* general-purpose counters per CPU */
  unsigned int pair_event;     /* event select the kernel schedules on an adjacent pair of general
                              counters; 0 = none */
  unsigned char generic_fixed; /* instructions / cycles / ref-cycles run on fixed counters */
  unsigned char ref_cycles;    /* the class has ref-cycles */
};

/* Skylake-SP through Granite Rapids: 8 general counters per CPU with HT off (every measured
 * node) plus fixed counters for instructions, cycles and ref-cycles. full sums the 8 per-width
 * FP_ARITH umasks; reduced sums 0x04 and 0x80 plus the combined umasks 0x03 (1 FLOP), 0x18 (4)
 * and 0x60 (8), 5 general counters for the same FLOP total. The per-width umasks feed their own
 * keys in both modes; the combined ones feed no key and open in reduced only. */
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
            [X86_CORE_FP_1_FLOP] = IN_REDUCED,
            [X86_CORE_FP_4_FLOPS] = IN_REDUCED,
            [X86_CORE_FP_8_FLOPS] = IN_REDUCED,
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
 * double, 0x80 scalar double); single precision is the total minus double. The double pair feeds
 * amd_fp_dp_ops in every mode; where it cannot fit one group beside cycles, instructions and the
 * total, only the total stays always on. */
static const struct x86_core_row g_amd_zen5 = {
    .code =
        {
            [X86_CORE_AMD_RET_INSTR] = 0x00c0,
            [X86_CORE_AMD_FLOPS] = 0x0f03,
            [X86_CORE_AMD_FLOPS_DP_PD] = 0xaf03,
            [X86_CORE_AMD_FLOPS_DP_SD] = 0x8f03,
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

/* Composite ids for perf_rotate_partition: the events one published key sums. */
#define COMPOSITE_FLOP_TOTAL 1 /* fp_ops_retired: the mode's FLOP-total members */
#define COMPOSITE_DP 2         /* amd_fp_dp_ops: Zen5 packed + scalar double */

/* Always-on classes of the rotation plan. */
#define AO_GENERIC 1U /* instructions, cycles, ref-cycles */
#define AO_FLOP 2U    /* the mode's FLOP-total members */

/* How begin opened the set: it fits the counters, the kernel multiplexes it (full with a raised
 * interval, or no known budget), or the reader rotates it in G groups. */
enum x86_verdict { X86_FITS, X86_OPENED, X86_ROTATED };

struct x86_core_slot {
  unsigned long long life;
  unsigned char opened;   /* the fd opened on this CPU */
  unsigned char measured; /* read OK at least once since begin */
};

/* Per-CPU D6 time lifetimes (ns). */
struct x86_core_cpu_times {
  unsigned long long enabled;
  unsigned long long running;
  double solo;
};

static struct x86_core_slot *g_slots;      /* ncpus x X86_CORE_NEVENTS */
static struct x86_core_cpu_times *g_times; /* ncpus */
/* General counters event e occupies: 0 on a fixed counter, 2 for the paired event, else 1. */
static unsigned char g_event_gp_slots[X86_CORE_NEVENTS];
static struct x86_core_plan g_plan;
static enum cpu_counter_mode g_mode;
/* 1 + the lower-indexed event with the same attr (AMD sysfs `instructions` is raw 0xc0) whose
 * counter event e shares instead of opening a second one; 0 = own fds. */
static unsigned char g_alias_of[X86_CORE_NEVENTS];
/* The rotator's events: event of rotator index i, rotator index of event e (-1: none). */
static int g_rot_ev[X86_CORE_NEVENTS];
static int g_rot_of[X86_CORE_NEVENTS];
static int g_rot_n;
static struct perf_event_attr g_attrs[X86_CORE_NEVENTS];
static struct perf_rotate *g_rot;
/* The rotator's partition now (group per rotator event) and begin's, restored when no holder is
 * left. */
static int g_group_of[X86_CORE_NEVENTS];
static int g_begin_group_of[X86_CORE_NEVENTS];
static int g_begin_groups;
/* The configured open behind open_counted, and per event the first failed open's errno. */
static perf_group_open_fn g_open;
static int g_open_errno[X86_CORE_NEVENTS];
static int g_have_solo;
static struct pmu_contention *g_contention; /* per-CPU verdict; NULL without a solo baseline */
/* A holder re-plan reopened the groups: the next collect reads nothing (READ_FAILED, the next
 * read spans the gap); cpu_counter_metrics republishes the schema G once. */
static int g_skip_read;
static int g_replanned;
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

/* 1 when the fp_ops_retired of the mode with bit @p mode_bit sums row event @p e. */
static int flop_total_member(const struct x86_core_row *row, int e, unsigned int mode_bit)
{
  return row != NULL && row->code[e] != 0 && x86_core_event_flop_weight(e) != 0 &&
         (row->modes[e] == 0 || (row->modes[e] & mode_bit) != 0);
}

/* 0 for the events no key reads by itself: the combined Intel umasks and the AMD FLOP total
 * only feed fp_ops_retired. */
static int event_has_key(int e)
{
  return e != X86_CORE_FP_1_FLOP && e != X86_CORE_FP_4_FLOPS && e != X86_CORE_FP_8_FLOPS &&
         e != X86_CORE_AMD_FLOPS;
}

static void cfg_defaults(const struct x86_core_perf_cfg *in, struct x86_core_perf_cfg *out)
{
  memset(out, 0, sizeof(*out));
  if (in != NULL)
    *out = *in;
  if (out->devices_dir == NULL)
    out->devices_dir = PERF_DEVICES_DIR;
  if (out->hooks.open == NULL)
    out->hooks.open = perf_group_open_cpu;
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

/* The `cpu` PMU mux interval and the kernel default, in ms (-1 unknown). */
static struct perf_mux cpu_mux(const struct x86_core_perf_cfg *c)
{
  char pmu_dir[512];
  int n = snprintf(pmu_dir, sizeof(pmu_dir), "%s/cpu", c->devices_dir);

  return perf_read_mux(n < (int)sizeof(pmu_dir) ? pmu_dir : NULL, c->tick_ns);
}

enum cpu_counter_mode x86_core_perf_resolve_mode(const struct x86_core_perf_cfg *cfg)
{
  struct x86_core_perf_cfg c;
  struct perf_mux m;

  cfg_defaults(cfg, &c);
  if (c.mode == CPU_COUNTER_MODE_REDUCED || c.mode == CPU_COUNTER_MODE_FULL)
    return c.mode;
  m = cpu_mux(&c);
  if (m.interval_ms < 0 || m.default_ms < 0)
    monitor_log_warn("x86_core_perf: cpu_counter_mode auto: cannot read "
                     "%s/cpu/perf_event_mux_interval_ms or the timer tick; using reduced\n",
                     c.devices_dir);
  return cpu_counter_mode_auto_resolve(m.interval_ms, m.default_ms);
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
      ok[e] = X86_CORE_EV_OPEN;
    } else if (row != NULL && row->code[e] != 0) {
      ok[e] = (event_has_key(e) || flop_total_member(row, e, mode_bit)) ? X86_CORE_EV_OPEN
                                                                        : X86_CORE_EV_UNUSED;
      perf_attr_raw(&attrs[e], type, row->code[e]);
    }
    n += ok[e] == X86_CORE_EV_OPEN;
  }
  return n;
}

static void plan_empty(struct x86_core_plan *p)
{
  p->groups = 1;
  memset(p->group, X86_CORE_NOT_OPEN, sizeof(p->group));
  memset(p->flop_total, 0, sizeof(p->flop_total));
}

void x86_core_perf_cleanup(void)
{
  perf_rotate_close(g_rot);
  free(g_slots);
  free(g_times);
  pmu_contention_free(g_contention);
  g_rot = NULL;
  g_slots = NULL;
  g_times = NULL;
  g_contention = NULL;
  g_have_solo = 0;
  g_skip_read = 0;
  g_replanned = 0;
  g_mode = CPU_COUNTER_MODE_AUTO;
  memset(g_event_gp_slots, 0, sizeof(g_event_gp_slots));
  memset(g_alias_of, 0, sizeof(g_alias_of));
  memset(g_open_errno, 0, sizeof(g_open_errno));
  plan_empty(&g_plan);
  g_begin_groups = 1;
  g_rot_n = 0;
  g_ncpus = 0;
  g_ready = 0;
}

/* The rotator event with @p attr's type and config (opened events are unique by both), or -1. */
static int event_of_attr(const struct perf_event_attr *attr)
{
  int i;

  for (i = 0; i < g_rot_n; i++) {
    const struct perf_event_attr *a = &g_attrs[g_rot_ev[i]];

    if (a->type == attr->type && a->config == attr->config)
      return g_rot_ev[i];
  }
  return -1;
}

/* The rotator's open hook: the configured open behind the perf_open fault point (subject: the
 * event name); records whether the event opened on the CPU (every open and reopen) and its first
 * failed open's errno. */
static int open_counted(const struct perf_event_attr *attr, int cpu, int group_fd)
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
  g_slots[cpu * X86_CORE_NEVENTS + e].opened = fd >= 0;
  if (fd < 0 && g_open_errno[e] == 0)
    g_open_errno[e] = errno;
  return fd;
}

/* 1 + the lower-indexed open event with the same type and config as @p e, or 0. */
static int same_attr_as(const int ok[X86_CORE_NEVENTS], int e)
{
  int j;

  for (j = 0; j < e; j++) {
    if (ok[j] == X86_CORE_EV_OPEN && g_attrs[j].type == g_attrs[e].type &&
        g_attrs[j].config == g_attrs[e].config)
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

/* What begin planned: the general slots of the set, the counters free for it and the verdict. */
struct x86_budget {
  int watchdog;          /* nmi_watchdog value, -1 unreadable (assumed on) */
  unsigned int needed;   /* general slots of every event the rotator opens */
  unsigned int counters; /* general counters per CPU: the row's, capped by cfg gp_counters */
  unsigned int free;     /* counters minus the one the watchdog holds off Intel */
  enum x86_verdict verdict;
  unsigned int always_on; /* AO_* classes always on when the set rotates */
};

/* Begin's budget, which a holder re-plan starts from. */
static struct x86_budget g_budget;

/* The rotator's events (every open, non-alias event), their slots and FLOP-total roles, and the
 * counter budget. */
static struct x86_budget plan_events(const struct x86_core_perf_cfg *c,
                                     const struct x86_core_row *row, const int ok[X86_CORE_NEVENTS])
{
  struct x86_budget b = {(int)perf_read_uint_file(c->nmi_watchdog_path), 0, 0, 0, X86_FITS, 0};
  int wd_on = b.watchdog != 0;
  int e;

  b.counters = row != NULL ? row->gp_counters : 0;
  if (c->gp_counters != 0 && (b.counters == 0 || c->gp_counters < b.counters))
    b.counters = c->gp_counters;
  b.free = b.counters - ((wd_on && b.counters > 0 && (row == NULL || !row->generic_fixed)) ? 1 : 0);
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    g_rot_of[e] = -1;
    if (ok[e] != X86_CORE_EV_OPEN)
      continue;
    g_plan.flop_total[e] = (unsigned char)flop_total_member(row, e, MODE_BIT(g_mode));
    if ((g_alias_of[e] = (unsigned char)same_attr_as(ok, e)) != 0)
      continue;
    g_event_gp_slots[e] = event_gp_slots(row, e, wd_on);
    b.needed += g_event_gp_slots[e];
    g_rot_of[e] = g_rot_n;
    g_rot_ev[g_rot_n++] = e;
  }
  return b;
}

/* perf_rotate_partition composite id of event @p e. */
static int event_composite(int e)
{
  if (g_plan.flop_total[e])
    return COMPOSITE_FLOP_TOTAL;
  return (e == X86_CORE_AMD_FLOPS_DP_PD || e == X86_CORE_AMD_FLOPS_DP_SD) ? COMPOSITE_DP : 0;
}

/* Partition of the rotator events with the AO_* classes @p ao always on, into @p group_out.
 * @p dp_whole: the amd_fp_dp_ops pair must also fit one group. @return G, or -1. */
static int try_partition(unsigned int ao, int dp_whole, unsigned int free, int *group_out)
{
  struct perf_rotate_event ev[X86_CORE_NEVENTS];
  long capacity = (long)free, dp = 0;
  int i;

  for (i = 0; i < g_rot_n; i++) {
    int e = g_rot_ev[i];
    unsigned int cls = e < X86_CORE_NGENERIC ? AO_GENERIC : (g_plan.flop_total[e] ? AO_FLOP : 0);

    ev[i].slots = g_event_gp_slots[e];
    ev[i].composite = event_composite(e);
    ev[i].always_on = (cls & ao) != 0;
    if (ev[i].always_on)
      capacity -= (long)ev[i].slots;
    else if (ev[i].composite == COMPOSITE_DP)
      dp += (long)ev[i].slots;
  }
  if (capacity < 0 || (dp_whole && dp > capacity))
    return -1;
  return perf_rotate_partition(ev, (size_t)g_rot_n, free, group_out);
}

/* Rotation plan for a set that does not fit: cycles and instructions plus the mode's FLOP-total
 * members always on when the amd_fp_dp_ops pair still fits one group beside them; else the
 * FLOP-total members alone when the row has that pair (Zen5); else cycles and instructions; else
 * nothing. @return G (group_out filled, b->always_on set), or -1 when no plan fits. */
static int plan_rotation(struct x86_budget *b, int *group_out)
{
  static const struct {
    unsigned int ao;
    int dp_whole;
  } levels[] = {{AO_GENERIC | AO_FLOP, 1}, {AO_FLOP, 0}, {AO_GENERIC, 0}, {0, 0}};
  int has_dp = g_rot_of[X86_CORE_AMD_FLOPS_DP_PD] >= 0 || g_rot_of[X86_CORE_AMD_FLOPS_DP_SD] >= 0;
  size_t k;

  for (k = 0; k < sizeof(levels) / sizeof(levels[0]); k++) {
    int g;

    if (levels[k].ao == AO_FLOP && !has_dp)
      continue;
    g = try_partition(levels[k].ao, levels[k].dp_whole, b->free, group_out);
    if (g >= 1) {
      b->always_on = levels[k].ao;
      return g;
    }
  }
  return -1;
}

/* g_plan.groups and g_plan.group[] from the rotator partition @p group_of in @p g groups (an
 * alias reports its source's group). */
static void plan_set_groups(const int group_of[X86_CORE_NEVENTS], int g)
{
  int e;

  g_plan.groups = g;
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    int src = g_alias_of[e] != 0 ? g_alias_of[e] - 1 : e;

    g_plan.group[e] =
        g_rot_of[src] >= 0 ? (signed char)group_of[g_rot_of[src]] : (signed char)X86_CORE_NOT_OPEN;
  }
}

/* 1 when the full mode opens the whole set because the site raised the mux interval. */
static int full_raised(const struct perf_mux *m)
{
  return g_mode == CPU_COUNTER_MODE_FULL &&
         cpu_counter_mode_auto_resolve(m->interval_ms, m->default_ms) == CPU_COUNTER_MODE_FULL;
}

/* Fills g_plan.group and b->verdict: whole when the set fits, when full runs at a raised mux
 * interval, or when the budget is unknown (no row); otherwise rotated. */
static void plan_groups(const struct x86_core_row *row, const struct perf_mux *m,
                        struct x86_budget *b, int group_of[X86_CORE_NEVENTS])
{
  int i, g = 1;

  for (i = 0; i < g_rot_n; i++)
    group_of[i] = PERF_ROTATE_ALWAYS_ON;
  if (row == NULL || b->free == 0) {
    b->verdict = (b->free > 0 && b->needed <= b->free) ? X86_FITS : X86_OPENED;
  } else if (b->needed <= b->free) {
    b->verdict = X86_FITS;
  } else if (full_raised(m)) {
    b->verdict = X86_OPENED;
  } else if ((g = plan_rotation(b, group_of)) > 1) {
    b->verdict = X86_ROTATED;
  } else {
    for (i = 0; i < g_rot_n; i++)
      group_of[i] = PERF_ROTATE_ALWAYS_ON;
    g = 1;
    b->verdict = X86_OPENED;
    monitor_log_warn("x86_core_perf: %u general slots cannot be split into perf groups that fit "
                     "%u free counters; the kernel multiplexes them\n",
                     b->needed, b->free);
  }
  plan_set_groups(group_of, g);
}

/* One log line per event that failed to open on any CPU. @return events open on some CPU. */
static int log_open_failures(void)
{
  int i, cpu, n_open = 0;

  for (i = 0; i < g_rot_n; i++) {
    int e = g_rot_ev[i];
    int opened = 0;

    for (cpu = 0; cpu < g_ncpus; cpu++)
      opened += g_slots[cpu * X86_CORE_NEVENTS + e].opened;
    n_open += opened > 0;
    if (opened < g_ncpus)
      monitor_log_warn("x86_core_perf: %s open failed on %d of %d CPU(s) (%s); key emits its "
                       "sentinel there\n",
                       g_event_names[e], g_ncpus - opened, g_ncpus,
                       strerror(g_open_errno[e] != 0 ? g_open_errno[e] : EINVAL));
  }
  return n_open;
}

/* Appends the names of the events in group @p grp (PERF_ROTATE_ALWAYS_ON: the always-on ones). */
static void append_group_names(char *buf, size_t cap, int grp)
{
  int i;

  for (i = 0; i < g_rot_n; i++) {
    size_t len = strlen(buf);

    if (g_plan.group[g_rot_ev[i]] == grp && len < cap)
      snprintf(buf + len, cap - len, " %s", g_event_names[g_rot_ev[i]]);
  }
}

/* One INFO line naming the always-on events and each rotation group. */
static void log_groups(void)
{
  char line[768] = "x86_core_perf: always on:";
  int k;

  append_group_names(line, sizeof(line), PERF_ROTATE_ALWAYS_ON);
  for (k = 0; k < g_plan.groups; k++) {
    size_t len = strlen(line);

    if (len < sizeof(line))
      snprintf(line + len, sizeof(line) - len, "; group %d:", k);
    append_group_names(line, sizeof(line), k);
  }
  monitor_log_info("%s\n", line);
}

/* The one begin verdict line; for a rotated set, the always-on events and each group, and the
 * warning when the mode's always-on set does not fit because the CPU has fewer counters than its
 * row. */
static void log_verdict(const struct x86_core_perf_cfg *c, processor_t proc,
                        const struct x86_core_row *row, const struct x86_budget *b,
                        const struct perf_mux *m)
{
  char interval[24] = "unknown", dflt[24] = "unknown", wd[24] = "unknown", result[24];
  unsigned int mode_ao = g_mode == CPU_COUNTER_MODE_REDUCED ? (AO_GENERIC | AO_FLOP) : AO_GENERIC;

  if (m->interval_ms >= 0)
    snprintf(interval, sizeof(interval), "%ld", m->interval_ms);
  if (m->default_ms >= 0)
    snprintf(dflt, sizeof(dflt), "%ld", m->default_ms);
  if (b->watchdog >= 0)
    snprintf(wd, sizeof(wd), "%d", b->watchdog != 0);
  if (b->verdict == X86_ROTATED)
    snprintf(result, sizeof(result), "rotated %d", g_plan.groups);
  else
    snprintf(result, sizeof(result), "%s", b->verdict == X86_FITS ? "fits" : "opened");
  monitor_log_info(
      "x86_core_perf: cpu_counter_mode=%s (requested %s, interval %s ms, default %s "
      "ms), %u general slots needed, %u counters, nmi_watchdog=%s: %s%s\n",
      cpu_counter_mode_name(g_mode), cpu_counter_mode_name(c->mode), interval, dflt, b->needed,
      b->counters, wd, result,
      (g_mode == CPU_COUNTER_MODE_REDUCED && (proc == EMERALD_RAPIDS || proc == GRANITE_RAPIDS))
          ? ", unverified on this class"
          : "");
  if (b->verdict != X86_ROTATED)
    return;
  log_groups();
  if (row != NULL && b->counters < row->gp_counters && (b->always_on & mode_ao) != mode_ao)
    monitor_log_warn("x86_core_perf: %u general counters per CPU (row expects %u: hyperthreading "
                     "on or a VM): the cpu_counter_mode %s always-on set does not fit; its events "
                     "rotate in %d groups\n",
                     b->counters, row->gp_counters, cpu_counter_mode_name(g_mode), g_plan.groups);
}

/* Holder budget re-plan (pmu_contention_replan_fn): the partition for @p counters general
 * counters (begin's plan when they are all free; else the rotation plan for that budget, always-on
 * events included when the budget falls below the always-on set). A changed partition reopens
 * the rotator (seeded, restarted at group 0), makes the next collect read nothing and asks for a
 * stats header so the banner and schema show the new G. */
static int x86_replan(unsigned int counters)
{
  struct x86_budget b = g_budget;
  int group_of[X86_CORE_NEVENTS];
  int i, g;

  if (counters >= g_budget.free) {
    memcpy(group_of, g_begin_group_of, sizeof(group_of));
    g = g_begin_groups;
  } else {
    b.free = counters;
    for (i = 0; i < g_rot_n; i++)
      group_of[i] = PERF_ROTATE_ALWAYS_ON;
    g = b.needed <= counters ? 1 : plan_rotation(&b, group_of);
    if (g < 1)
      return -1;
  }
  if (g == g_plan.groups && memcmp(group_of, g_group_of, (size_t)g_rot_n * sizeof(int)) == 0)
    return 0;
  if (perf_rotate_reopen(g_rot, group_of, g) != 0)
    return -1;
  memcpy(g_group_of, group_of, sizeof(g_group_of));
  plan_set_groups(group_of, g);
  g_skip_read = 1;
  g_replanned = 1;
  stats_format_request_header();
  log_groups();
  return 1;
}

/* Per-CPU contention state for the resolved mode, with the holder budget on the free counters
 * (reduced only: full keeps its plan beside any holder); none without a solo baseline. */
static void contention_begin(const struct x86_core_perf_cfg *c, const struct perf_mux *m)
{
  struct pmu_contention_cfg cc = c->contention;
  char note[256];

  if (!g_have_solo)
    return;
  pmu_contention_mode_note(g_mode, c->mode, m, note, sizeof(note));
  cc.gate = g_mode == CPU_COUNTER_MODE_REDUCED;
  cc.mode_note = note;
  cc.free_counters = g_budget.free;
  cc.keep_plan = g_mode == CPU_COUNTER_MODE_FULL;
  cc.replan = x86_replan;
  g_contention = pmu_contention_new(g_ncpus, &cc);
}

/* Opens the planned set on CPUs 0..g_ncpus-1 through the rotator. @return 0, -1 on no memory. */
static int open_rotator(const struct x86_core_perf_cfg *c, const int group_of[X86_CORE_NEVENTS])
{
  struct perf_event_attr attrs[X86_CORE_NEVENTS];
  struct perf_rotate_hooks hooks = c->hooks;
  int *cpus = malloc((size_t)g_ncpus * sizeof(*cpus));
  int i;

  if (cpus == NULL)
    return -1;
  for (i = 0; i < g_ncpus; i++)
    cpus[i] = i;
  for (i = 0; i < g_rot_n; i++)
    attrs[i] = g_attrs[g_rot_ev[i]];
  g_open = c->hooks.open;
  hooks.open = open_counted;
  g_rot = perf_rotate_open(attrs, group_of, (size_t)g_rot_n, g_plan.groups, cpus, g_ncpus, &hooks);
  free(cpus);
  return g_rot != NULL ? 0 : -1;
}

int x86_core_perf_begin(int ncpus, processor_t proc, const struct x86_core_perf_cfg *cfg)
{
  struct x86_core_perf_cfg c, resolved;
  struct x86_budget b;
  struct perf_mux mux;
  int ok[X86_CORE_NEVENTS], group_of[X86_CORE_NEVENTS];
  const struct x86_core_row *row = class_row(proc);
  uint32_t type = 0;
  char pmu_dir[512];
  int n_open;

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
  if (x86_core_perf_resolve(proc, &resolved, g_attrs, ok) < 0)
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
  g_mode = resolved.mode;
  b = plan_events(&c, row, ok);
  mux = cpu_mux(&c);
  plan_groups(row, &mux, &b, group_of);
  if (open_rotator(&c, group_of) != 0 || (n_open = log_open_failures()) == 0) {
    x86_core_perf_cleanup();
    return -1;
  }
  g_budget = b;
  memcpy(g_group_of, group_of, sizeof(g_group_of));
  memcpy(g_begin_group_of, group_of, sizeof(g_begin_group_of));
  g_begin_groups = g_plan.groups;
  g_have_solo = row != NULL && b.free > 0;
  monitor_log_info("x86_core_perf: %d core counters open on %d CPU(s), class %s (scaled by "
                   "enabled/running%s)\n",
                   n_open, ncpus, class_name(proc),
                   g_have_solo ? "" : "; unknown counter budget: no solo baseline");
  log_verdict(&c, proc, row, &b, &mux);
  contention_begin(&c, &mux);
  perf_rotate_set_core(g_rot);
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

void x86_core_perf_plan(struct x86_core_plan *out)
{
  if (out == NULL)
    return;
  if (g_ready)
    *out = g_plan;
  else
    plan_empty(out);
}

/* In reduced, a gated CPU's FLOP-total members that read OK, or whose group is rotated out,
 * publish PMU_CONTENDED: the gate withholds the interval, so no member may be bridged across it.
 * Runs after the event loop so alias slots (copied from their source inside it) are covered. */
static void gate_flop_codes(struct x86_core_counts *out)
{
  int e;

  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    if (out->plan.flop_total[e] && out->have[e] &&
        (out->code[e] == STATS_SENTINEL_OK || out->code[e] == STATS_SENTINEL_ROTATED_OUT))
      out->code[e] = STATS_SENTINEL_PMU_CONTENDED;
  }
}

/* Folds rotator sample @p s of event @p e on @p cpu into @p out, the CPU's times @p t and the
 * contention inputs @p cs. */
static void take_sample(int cpu, int e, const struct perf_rotate_sample *s,
                        struct x86_core_counts *out, struct x86_core_cpu_times *t,
                        struct pmu_contention_sample *cs)
{
  struct x86_core_slot *slot = &g_slots[cpu * X86_CORE_NEVENTS + e];

  out->code[e] = (unsigned char)s->status;
  if (!slot->opened)
    return; /* the open's errno code */
  /* life only grows: a failed read or a rotated-out collect adds nothing, and the next measured
   * delta spans the gap. */
  if (s->status == STATS_SENTINEL_OK) {
    slot->measured = 1;
    if (s->delta > 0.0)
      slot->life += (unsigned long long)(s->delta + 0.5);
  }
  t->enabled += s->times.enabled;
  t->running += s->times.running;
  out->life[e] = slot->life;
  out->measured[e] = slot->measured;
  out->have[e] = 1;
  out->have_times = 1;
  if (g_event_gp_slots[e] == 0) { /* a fixed counter runs all of its enabled time */
    t->solo += (double)s->times.enabled;
    return;
  }
  if (s->status == STATS_SENTINEL_ROTATED_OUT)
    return;
  /* This collect's contention inputs: the always-on and active-group general-slot events. */
  cs->slots += g_event_gp_slots[e];
  cs->gp_enabled += s->times.enabled;
  cs->gp_running += s->times.running;
  if (g_plan.flop_total[e]) {
    cs->flop_enabled += s->times.enabled;
    cs->flop_running += s->times.running;
  }
}

/* The rotator's reading of CPU @p cpu, or READ_FAILED on every event in the collect right after
 * a holder re-plan reopened the groups (nothing read, so the next read spans the gap). */
static void read_cpu(int cpu, struct perf_rotate_sample *samples)
{
  int i;

  if (!g_skip_read) {
    perf_rotate_read_cpu(g_rot, cpu, samples);
    return;
  }
  memset(samples, 0, (size_t)g_rot_n * sizeof(*samples));
  for (i = 0; i < g_rot_n; i++)
    samples[i].status = STATS_SENTINEL_READ_FAILED;
}

void x86_core_perf_collect_cpu(int cpu, struct x86_core_counts *out)
{
  struct perf_rotate_sample samples[X86_CORE_NEVENTS];
  struct x86_core_cpu_times *t;
  struct pmu_contention_sample cs;
  int e;

  if (out == NULL)
    return;
  memset(out, 0, sizeof(*out));
  memset(out->code, STATS_SENTINEL_NOT_PRESENT, sizeof(out->code));
  plan_empty(&out->plan);
  if (!g_ready || cpu < 0 || cpu >= g_ncpus)
    return;
  memset(&cs, 0, sizeof(cs));
  t = &g_times[cpu];
  out->plan = g_plan;
  read_cpu(cpu, samples);
  for (e = 0; e < X86_CORE_NEVENTS; e++) {
    if (g_alias_of[e] != 0) { /* the source event was read earlier in this loop */
      int src = g_alias_of[e] - 1;

      out->life[e] = out->life[src];
      out->have[e] = out->have[src];
      out->code[e] = out->code[src];
      out->measured[e] = out->measured[src];
    } else if (g_rot_of[e] >= 0) {
      take_sample(cpu, e, &samples[g_rot_of[e]], out, t, &cs);
    }
  }
  /* Solo share of the set counting now: the always-on and active-group slots on the free
   * counters (1 for a fitting or self-rotated set). */
  cs.solo_share = g_have_solo ? pmu_contention_solo_share(cs.slots, g_budget.free) : 0.0;
  t->solo += (double)cs.gp_enabled * cs.solo_share;
  if (pmu_contention_feed(g_contention, cpu, &cs))
    gate_flop_codes(out);
  out->pmu_enabled_ns = t->enabled;
  out->pmu_running_ns = t->running;
  out->have_solo = (unsigned char)(out->have_times && g_have_solo);
  out->pmu_solo_ns = out->have_solo ? (unsigned long long)(t->solo + 0.5) : 0ULL;
}

enum pmu_contention_change x86_core_perf_contention_tick(void)
{
  if (!g_ready)
    return PMU_CONTENTION_NONE;
  g_skip_read = 0; /* the post-reopen collect is over; a re-plan in this tick sets it again */
  return pmu_contention_tick(g_contention, "x86_core_perf");
}

int x86_core_perf_take_replan(void)
{
  int replanned = g_replanned;

  g_replanned = 0;
  return replanned;
}

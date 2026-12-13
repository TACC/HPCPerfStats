/* arm_core_perf: Grace core event resolution (O12), the self-rotation plan per cpu_counter_mode
 * (every event opens, none DISABLED), scaled per-CPU lifetimes, the contention gate and the
 * outside-holder budget (re-plan in reduced; full and a holder that alone overflows never re-plan).
 *
 * Finding #8 (c122-018, Neoverse V2 MIDR 0x410fd4f0): the kernel names only cpu_cycles (0x11)
 * and inst_retired (0x08); the seven FP / SVE INT events come from the MIDR raw-code table.
 * Regression for the 2026-11-13 "always zero" finding: the Grace FP keys were never programmed. */
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "arm_core_perf.h"
#include "monitor_log.h"
#include "stats_text_format.h"
#include "test_fake_perf.h"

#define CORE_TYPE 8

static char g_root[512];
static char g_dev[600];
static char g_midr[600];
static char g_cpuinfo[600];

static struct arm_core_perf_cfg cfg(void)
{
  struct arm_core_perf_cfg c;

  memset(&c, 0, sizeof(c));
  c.devices_dir = g_dev;
  c.midr_path = g_midr;
  c.cpuinfo_path = g_cpuinfo;
  c.open_fn = fake_perf_open_group;
  c.ioctl_fn = fake_perf_ioctl;
  c.now_ns = fake_clock_ns;
  c.mode = CPU_COUNTER_MODE_FULL; /* the nine-event set unless a test picks a mode */
  c.tick_ns = 1000000LL;
  c.contention.proc_root = g_dev; /* holder scan on the fake tree, never the host /proc */
  return c;
}

/* Grace-like sysfs: armv8_pmuv3_0 names only cpu_cycles / inst_retired. */
static void make_tree(const char *midr)
{
  fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_dev, sizeof(g_dev), "%s/devices", g_root);
  snprintf(g_midr, sizeof(g_midr), "%s/midr_el1", g_root);
  snprintf(g_cpuinfo, sizeof(g_cpuinfo), "%s/cpuinfo", g_root);
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/type", "8\n");
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/format/event", "config:0-15\n");
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/events/cpu_cycles", "event=0x0011\n");
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/events/inst_retired", "event=0x0008\n");
  fake_sysfs_write(g_root, "devices/nvidia_scf_pmu_0/type", "25\n");
  if (midr != NULL)
    fake_sysfs_write(g_root, "midr_el1", midr);
}

static void test_read_midr_sysfs_then_cpuinfo(void)
{
  unsigned long long m = 0;

  make_tree("0x00000000410fd4f0\n");
  assert(arm_core_perf_read_midr(g_midr, g_cpuinfo, &m) == 0 && m == 0x410fd4f0ULL);
  /* midr_el1 absent: rebuilt from /proc/cpuinfo implementer / part. */
  make_tree(NULL);
  fake_sysfs_write(g_root, "cpuinfo",
                   "processor\t: 0\nBogoMIPS\t: 2000.00\nCPU implementer\t: 0x41\n"
                   "CPU architecture: 8\nCPU variant\t: 0x0\nCPU part\t: 0xd4f\n");
  assert(arm_core_perf_read_midr(g_midr, g_cpuinfo, &m) == 0);
  assert(m == ((0x41ULL << 24) | (0xd4fULL << 4)));
  /* Neither source: error. */
  make_tree(NULL);
  assert(arm_core_perf_read_midr(g_midr, g_cpuinfo, &m) == -1);
  assert(arm_core_perf_read_midr(g_midr, g_cpuinfo, NULL) == -1);
}

static void test_resolve_neoverse_v2_table(void)
{
  struct arm_core_perf_cfg c;
  struct perf_event_attr a[ARM_CORE_NEVENTS];
  int ok[ARM_CORE_NEVENTS];
  unsigned long long midr = 0;
  static const unsigned long long want[ARM_CORE_NEVENTS] = {0x11,   0x08,   0x801C, 0x8018, 0x8014,
                                                            0x80C1, 0x80C0, 0x80E3, 0x80E7};
  int e;

  make_tree("0x00000000410fd4f0\n");
  c = cfg();
  assert(arm_core_perf_resolve(&c, a, ok, &midr) == ARM_CORE_NEVENTS);
  assert(midr == 0x410fd4f0ULL);
  for (e = 0; e < ARM_CORE_NEVENTS; e++) {
    assert(ok[e]);
    assert(a[e].type == CORE_TYPE); /* armv8_pmuv3 type from sysfs, not PERF_TYPE_RAW */
    assert(a[e].config == want[e]);
    assert(a[e].read_format == (PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING));
  }
  /* A sysfs name wins over the table when the kernel exposes it. */
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/events/fp_dp_spec", "event=0x4242\n");
  assert(arm_core_perf_resolve(&c, a, ok, NULL) == ARM_CORE_NEVENTS);
  assert(a[ARM_CORE_FP_DP].config == 0x4242);
}

static void test_resolve_unknown_midr_only_named_events(void)
{
  struct arm_core_perf_cfg c;
  struct perf_event_attr a[ARM_CORE_NEVENTS];
  int ok[ARM_CORE_NEVENTS];
  unsigned long long midr = 0;
  int e;

  make_tree("0x00000000410fd400\n"); /* part 0xd40: no table row */
  c = cfg();
  assert(arm_core_perf_resolve(&c, a, ok, &midr) == 2);
  assert(ok[ARM_CORE_CYC] && ok[ARM_CORE_INS]);
  for (e = ARM_CORE_FP_DP; e < ARM_CORE_NEVENTS; e++)
    assert(!ok[e]);
  /* No core PMU at all. */
  fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_dev, sizeof(g_dev), "%s/devices", g_root);
  fake_sysfs_mkdir(g_root, "devices/nvidia_scf_pmu_0");
  assert(arm_core_perf_resolve(&c, a, ok, &midr) == -1);
  assert(arm_core_perf_resolve(&c, NULL, ok, &midr) == -1);
}

/* One collect is COLLECT_NS of wall time on the fake rotator clock. */
#define COLLECT_NS 1000ULL

/* Cumulative {value, enabled, running} per fake call. */
static uint64_t g_cum[FAKE_PERF_MAX][3];
static long long g_now_ns; /* contention clock */

static long long fake_clock(void)
{
  return g_now_ns;
}

/* 1 when fake call @p i leads a perf group (PERF_FORMAT_GROUP and no group_fd of its own). */
static int is_leader(int i)
{
  return (g_fake_perf_calls[i].read_format & PERF_FORMAT_GROUP) &&
         g_fake_perf_calls[i].group_fd == -1;
}

/* One collect on the fake PMU: every counting fd (each always-on fd, and each enabled group
 * leader with its members in one PERF_FORMAT_GROUP record) gains @p value counts per event and
 * @p enabled ns; the cycle event (0x11) runs @p cyc_run ns, every other event or group
 * @p gen_run ns. The rotator clock advances @p enabled ns. */
static void push_collect(uint64_t value, uint64_t enabled, uint64_t cyc_run, uint64_t gen_run)
{
  int i, j;

  for (i = 0; i < g_fake_perf_n; i++) {
    struct fake_perf_call *c = &g_fake_perf_calls[i];
    uint64_t vals[FAKE_PERF_MAX];
    uint64_t nr = 0;

    if (c->group_fd != -1 || !c->enabled || fake_perf_closed(i))
      continue;
    g_cum[i][1] += enabled;
    g_cum[i][2] += c->config == 0x11 ? cyc_run : gen_run;
    if (!is_leader(i)) {
      g_cum[i][0] += value;
      fake_perf_push(i, g_cum[i][0], g_cum[i][1], g_cum[i][2]);
      continue;
    }
    for (j = i; j < g_fake_perf_n; j++) {
      if (j != i && (g_fake_perf_calls[j].group_fd != c->rfd || fake_perf_closed(j)))
        continue;
      g_cum[j][0] += value;
      vals[nr++] = g_cum[j][0];
    }
    fake_perf_push_group(i, nr, g_cum[i][1], g_cum[i][2], vals);
  }
  fake_clock_set(fake_clock_ns() + enabled);
}

/* One collect of CPUs 0..ncpus-1 (CPU @p cpu's counts into @p m), then the rotation step that
 * cpu_counter_metrics runs after the CPU loop. */
static void collect(int ncpus, int cpu, struct arm_core_counts *m)
{
  struct arm_core_counts other;
  int c;

  for (c = 0; c < ncpus; c++)
    arm_core_perf_collect_cpu(c, c == cpu ? m : &other);
  perf_rotate_step(perf_rotate_core());
}

/* Neoverse V2 tree with the mux interval file (@p mux NULL: none); begin in @p mode on @p ncpus
 * CPUs with contention window 2, hold 60 s on the fake clock, logs captured in @p log (may be
 * NULL). */
static int begin_mode(enum cpu_counter_mode mode, int ncpus, const char *mux, FILE *log)
{
  struct arm_core_perf_cfg c = cfg();
  int rc;

  make_tree("0x00000000410fd4f0\n");
  if (mux != NULL)
    fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/perf_event_mux_interval_ms", mux);
  fake_perf_reset();
  memset(g_cum, 0, sizeof(g_cum));
  fake_clock_set(0);
  g_now_ns = 0;
  pmu_contention_rate_reset_for_test();
  c.mode = mode;
  c.contention.window = 2;
  c.contention.hold_s = 60.0;
  c.contention.clock_ns = fake_clock;
  monitor_log_set_stream(log);
  rc = arm_core_perf_begin(ncpus, &c);
  monitor_log_set_stream(NULL);
  return rc;
}

/* Lines of @p f containing @p needle; the last one (newline stripped) goes to @p last. */
static int count_lines(FILE *f, const char *needle, char *last, size_t cap)
{
  char line[512];
  int n = 0;

  fflush(f);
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

/* Every resolved event on every CPU opens and is not pinned; one collect at 25% running scales
 * the always-on cycle event and the active group's events, and the rotated-out group reads
 * ROTATED_OUT; cleanup closes every fd. */
static void test_begin_collect_scaled_lifetimes(void)
{
  struct arm_core_counts m;
  int cpu, e, i;

  assert(begin_mode(CPU_COUNTER_MODE_FULL, 2, NULL, NULL) == 0);
  assert(arm_core_perf_ready());
  assert(g_fake_perf_n == 2 * ARM_CORE_NEVENTS);
  for (i = 0; i < g_fake_perf_n; i++) {
    assert(g_fake_perf_calls[i].pinned == 0 && g_fake_perf_calls[i].exclusive == 0);
    assert(g_fake_perf_calls[i].cpu == 0 || g_fake_perf_calls[i].cpu == 1);
  }
  push_collect(100, COLLECT_NS, 250, 250);
  for (cpu = 0; cpu < 2; cpu++) {
    arm_core_perf_collect_cpu(cpu, &m);
    for (e = 0; e < ARM_CORE_NEVENTS; e++)
      assert(m.have[e]);
  }
  /* 100 counts at 25% running -> 400; the group's first activation spans the time since open. */
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_OK && m.life[ARM_CORE_CYC] == 400ULL);
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_OK && m.life[ARM_CORE_FP_DP] == 400ULL);
  assert(m.code[ARM_CORE_SVE_INT8] == STATS_SENTINEL_ROTATED_OUT);
  assert(m.life[ARM_CORE_SVE_INT8] == 0ULL && !m.measured[ARM_CORE_SVE_INT8]);
  /* Out-of-range CPU and NULL out are safe. */
  arm_core_perf_collect_cpu(5, &m);
  assert(m.have[ARM_CORE_CYC] == 0 && m.life[ARM_CORE_CYC] == 0);
  arm_core_perf_collect_cpu(0, NULL);
  arm_core_perf_cleanup();
  for (i = 0; i < g_fake_perf_n; i++)
    assert(fake_perf_closed(i));
  assert(!arm_core_perf_ready() && perf_rotate_core() == NULL);
  fake_perf_reset();
}

static void test_one_event_failing_leaves_others(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_counts m;

  make_tree("0x00000000410fd4f0\n");
  fake_perf_reset();
  memset(g_cum, 0, sizeof(g_cum));
  fake_perf_fail(0x8018, -1); /* FP_SP_SPEC fails on every CPU */
  c = cfg();
  assert(arm_core_perf_begin(2, &c) == 0);
  assert(g_fake_perf_n == 2 * (ARM_CORE_NEVENTS - 1));
  push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  collect(2, 1, &m);
  assert(!m.have[ARM_CORE_FP_SP] && m.life[ARM_CORE_FP_SP] == 0);
  assert(m.code[ARM_CORE_FP_SP] == STATS_SENTINEL_NOT_PRESENT);
  assert(m.have[ARM_CORE_CYC] && m.have[ARM_CORE_FP_DP] && m.have[ARM_CORE_SVE_INT16]);
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_OK); /* its group still reads */
  arm_core_perf_cleanup();
  fake_perf_reset();
  /* Partial: CYC fails only on CPU 1 (e.g. offline). */
  fake_perf_fail(0x11, 1);
  assert(arm_core_perf_begin(2, &c) == 0);
  arm_core_perf_collect_cpu(1, &m);
  assert(!m.have[ARM_CORE_CYC] && m.have[ARM_CORE_INS]);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.have[ARM_CORE_CYC]);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* An open errno maps to its sentinel code (EACCES PERMISSION_DENIED, EBUSY PMU_BUSY,
 * ENOENT/EINVAL NOT_PRESENT), an unnamed event is NOT_PRESENT, a failed read is READ_FAILED, and a
 * lifetime never decreases across a failed read, a re-seed or an unscheduled interval. */
static void test_event_sentinel_codes(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_counts m;
  unsigned long long life_before;
  int cyc, ins;

  make_tree("0x00000000410fd4f0\n");
  fake_perf_reset();
  fake_perf_fail_errno(0x8018, -1, EACCES); /* FP_SP_SPEC */
  c = cfg();
  assert(arm_core_perf_begin(1, &c) == 0);
  cyc = fake_perf_find(CORE_TYPE, 0x11, 0);
  ins = fake_perf_find(CORE_TYPE, 0x08, 0);
  assert(cyc >= 0 && ins >= 0);
  arm_core_perf_collect_cpu(0, &m); /* empty pipes: every open event READ_FAILED */
  assert(m.code[ARM_CORE_FP_SP] == STATS_SENTINEL_PERMISSION_DENIED && !m.have[ARM_CORE_FP_SP]);
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_READ_FAILED);
  fake_perf_push(cyc, 0, 0, 0);
  fake_perf_push(ins, 0, 0, 0);
  arm_core_perf_collect_cpu(0, &m); /* seed */
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_OK && m.code[ARM_CORE_INS] == STATS_SENTINEL_OK);
  fake_perf_push(cyc, 100, 1000, 500); /* partial multiplexing: scaled, no sentinel */
  fake_perf_push(ins, 100, 1000, 0);   /* never scheduled */
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_OK && m.life[ARM_CORE_CYC] == 200ULL);
  assert(m.code[ARM_CORE_INS] == STATS_SENTINEL_NOT_SCHEDULED && m.life[ARM_CORE_INS] == 0ULL);
  life_before = m.life[ARM_CORE_CYC];
  fake_perf_push(cyc, 10, 2000, 1000); /* counter went backwards: re-seed */
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_COUNTER_RESET);
  assert(m.life[ARM_CORE_CYC] == life_before);
  arm_core_perf_collect_cpu(0, &m); /* failed read keeps prev */
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_READ_FAILED && m.life[ARM_CORE_CYC] == life_before);
  fake_perf_push(cyc, 110, 4000, 2000); /* spans the failed tick: 100 x 2000 / 1000 */
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_OK && m.life[ARM_CORE_CYC] == life_before + 200ULL);
  arm_core_perf_cleanup();
  fake_perf_reset();

  fake_perf_fail_errno(0x8018, -1, EBUSY);
  assert(arm_core_perf_begin(1, &c) == 0);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_SP] == STATS_SENTINEL_PMU_BUSY);
  arm_core_perf_cleanup();
  fake_perf_reset();

  fake_perf_fail_errno(0x8018, -1, EINVAL);
  assert(arm_core_perf_begin(1, &c) == 0);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_SP] == STATS_SENTINEL_NOT_PRESENT);
  arm_core_perf_cleanup();
  fake_perf_reset();

  /* Unknown MIDR: the table events are unnamed, so NOT_PRESENT; out-of-range CPU likewise. */
  make_tree("0x00000000deadbeef\n");
  assert(arm_core_perf_begin(1, &c) == 0);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_NOT_PRESENT);
  arm_core_perf_collect_cpu(3, &m);
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_NOT_PRESENT);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* Self-rotation on a quiet node: full keeps cycles and INS always on and counts one group of 5
 * general events at a time, so the active set fits the 6 counters (solo share 1) and running
 * equals the solo-expected time. A group's collects add only its own events' times. */
static void test_sharing_self_rotation_solo_share_one(void)
{
  struct arm_core_counts m;

  assert(begin_mode(CPU_COUNTER_MODE_FULL, 1, "1\n", NULL) == 0);
  push_collect(10, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  collect(1, 0, &m); /* CYC, INS and group 0 (FIXED, SCALE, DP, SP, HP) */
  assert(m.have_times && m.have_solo);
  assert(m.pmu_enabled_ns == 7000ULL && m.pmu_running_ns == 7000ULL && m.pmu_solo_ns == 7000ULL);
  push_collect(10, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  collect(1, 0, &m); /* CYC, INS and group 1 (INT8, INT16) */
  assert(m.pmu_enabled_ns == 11000ULL && m.pmu_running_ns == 11000ULL);
  assert(m.pmu_solo_ns == 11000ULL);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* D6 correction, kept for the whole set the kernel multiplexes (full with a raised
 * interval): 8 general events on 6 counters run ~75% with no other program, which must read as
 * no outside sharing; with FP_SP failed the share is 6/7. */
static void test_sharing_kernel_multiplexed_whole_set(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_counts m;

  assert(begin_mode(CPU_COUNTER_MODE_FULL, 1, "10\n", NULL) == 0);
  push_collect(10, COLLECT_NS, COLLECT_NS, 750);
  collect(1, 0, &m);
  assert(m.pmu_enabled_ns == 9000ULL);           /* 9 events x 1000 ns */
  assert(m.pmu_running_ns == 1000ULL + 8 * 750); /* 7000 */
  assert(m.pmu_solo_ns == 1000ULL + 8 * 750);    /* CYC 1000 + 8 x 1000 x 6/8 */
  arm_core_perf_cleanup();
  fake_perf_reset();
  memset(g_cum, 0, sizeof(g_cum));
  fake_perf_fail(0x8018, -1);
  c = cfg();
  c.mode = CPU_COUNTER_MODE_FULL;
  assert(arm_core_perf_begin(1, &c) == 0);
  push_collect(10, COLLECT_NS, COLLECT_NS, 857);
  collect(1, 0, &m);
  assert(m.pmu_enabled_ns == 8000ULL && m.pmu_running_ns == 1000ULL + 7 * 857);
  assert(m.pmu_solo_ns == 1000ULL + 6000ULL); /* 7 x 1000 x 6/7 */
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* An outside holder (nvidia-powerd on GB200) leaves the general events 25% and the cycle event
 * 50%: running time falls below the solo-expected time by the outside share. */
static void test_sharing_outside_holder(void)
{
  struct arm_core_counts m;

  assert(begin_mode(CPU_COUNTER_MODE_FULL, 2, "1\n", NULL) == 0);
  push_collect(10, COLLECT_NS, 500, 250);
  collect(2, 1, &m);
  assert(m.pmu_enabled_ns == 7000ULL);
  assert(m.pmu_running_ns == 500ULL + 6 * 250); /* 2000 */
  assert(m.pmu_solo_ns == 7000ULL);
  assert(m.pmu_running_ns < m.pmu_solo_ns);
  /* Lifetimes accumulate across collects (group 1 now: CYC, INS, INT8, INT16). */
  push_collect(10, COLLECT_NS, 500, 250);
  collect(2, 1, &m);
  assert(m.pmu_enabled_ns == 11000ULL && m.pmu_running_ns == 3250ULL && m.pmu_solo_ns == 11000ULL);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* A core without a verified MIDR row has no known general-counter count: report enabled and
 * running time, but never a guessed solo baseline. */
static void test_sharing_unknown_midr_no_solo(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_counts m;

  make_tree("0x00000000410fd400\n"); /* part 0xd40: no table row, only CYC / INS named */
  fake_perf_reset();
  memset(g_cum, 0, sizeof(g_cum));
  c = cfg();
  assert(arm_core_perf_begin(1, &c) == 0);
  push_collect(10, COLLECT_NS, COLLECT_NS, 400);
  collect(1, 0, &m);
  assert(m.have_times && !m.have_solo);
  assert(m.pmu_enabled_ns == 2000ULL && m.pmu_running_ns == 1400ULL && m.pmu_solo_ns == 0);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* A collect with no sample read adds no time (the consumer computes no share from it), and a
 * CPU with no open event reports no times at all. */
static void test_sharing_no_sample_publishes_nothing(void)
{
  struct arm_core_counts m;

  assert(begin_mode(CPU_COUNTER_MODE_FULL, 1, "1\n", NULL) == 0);
  arm_core_perf_collect_cpu(0, &m); /* empty pipes */
  assert(m.have_times && m.pmu_enabled_ns == 0 && m.pmu_running_ns == 0 && m.pmu_solo_ns == 0);
  assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_READ_FAILED);
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_READ_FAILED);
  arm_core_perf_collect_cpu(3, &m); /* out of range */
  assert(!m.have_times && !m.have_solo && m.pmu_enabled_ns == 0);
  arm_core_perf_cleanup();
  arm_core_perf_collect_cpu(0, &m); /* not ready */
  assert(!m.have_times);
  fake_perf_reset();
}

static void test_unknown_midr_counts_only_cyc_ins(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_counts m;
  int e;

  make_tree("0x00000000410fd400\n");
  fake_perf_reset();
  c = cfg();
  assert(arm_core_perf_begin(1, &c) == 0);
  assert(g_fake_perf_n == 2);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.have[ARM_CORE_CYC] && m.have[ARM_CORE_INS]);
  for (e = ARM_CORE_FP_DP; e < ARM_CORE_NEVENTS; e++)
    assert(!m.have[e] && m.life[e] == 0 && m.code[e] == STATS_SENTINEL_NOT_PRESENT);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* The fake call of event config @p config on @p cpu (must exist). */
static struct fake_perf_call *call_of(uint64_t config, int cpu)
{
  int i = fake_perf_find(0, config, cpu);

  assert(i >= 0);
  return &g_fake_perf_calls[i];
}

static const uint64_t g_config[ARM_CORE_NEVENTS] = {0x11,   0x08,   0x801C, 0x8018, 0x8014,
                                                    0x80C1, 0x80C0, 0x80E3, 0x80E7};

/* Reduced on Grace (6 general counters): cycles (own counter), INS, FP_FIXED and FP_SCALE always
 * on, the other five rotate on 6 - 3 = 3 counters in G = 2 groups (FP_DP, FP_SP, FP_HP | INT8,
 * INT16). Every event opens; a rotated event reads ROTATED_OUT while its group is out and its next
 * active read spans the gap (wall scaling), so the lifetime bridges. */
static void test_grace_reduced_g2(void)
{
  struct arm_core_plan plan;
  struct arm_core_counts m;
  int cpu, e;

  assert(begin_mode(CPU_COUNTER_MODE_REDUCED, 2, "1\n", NULL) == 0);
  assert(arm_core_perf_mode() == CPU_COUNTER_MODE_REDUCED);
  assert(g_fake_perf_n == 2 * ARM_CORE_NEVENTS);
  assert(perf_rotate_groups(perf_rotate_core()) == 2);
  arm_core_perf_plan(&plan);
  assert(plan.groups == 2);
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    assert((plan.group[e] == PERF_ROTATE_ALWAYS_ON) == arm_core_event_in_reduced(e));
  assert(plan.group[ARM_CORE_FP_DP] == 0 && plan.group[ARM_CORE_FP_SP] == 0);
  assert(plan.group[ARM_CORE_FP_HP] == 0);
  assert(plan.group[ARM_CORE_SVE_INT8] == 1 && plan.group[ARM_CORE_SVE_INT16] == 1);
  for (cpu = 0; cpu < 2; cpu++) {
    for (e = 0; e < ARM_CORE_NEVENTS; e++) {
      struct fake_perf_call *c = call_of(g_config[e], cpu);

      if (arm_core_event_in_reduced(e))
        assert(c->group_fd == -1 && !(c->read_format & PERF_FORMAT_GROUP) && !c->disabled);
      else
        assert((c->read_format & PERF_FORMAT_GROUP) && c->disabled);
    }
    assert(fake_perf_groups_enabled(cpu) == 1);
  }
  push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  collect(2, 0, &m); /* group 0 */
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    assert(m.have[e] && m.code[e] != STATS_SENTINEL_DISABLED);
  assert(m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_OK && m.life[ARM_CORE_FP_FIXED] == 100ULL);
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_OK && m.life[ARM_CORE_FP_DP] == 100ULL);
  assert(m.code[ARM_CORE_SVE_INT8] == STATS_SENTINEL_ROTATED_OUT && m.life[ARM_CORE_SVE_INT8] == 0);
  assert(fake_perf_groups_enabled(0) == 1 && fake_perf_groups_enabled(1) == 1);
  push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  collect(2, 0, &m); /* group 1: its first activation spans both collects since open */
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_ROTATED_OUT && m.life[ARM_CORE_FP_DP] == 100ULL);
  assert(m.code[ARM_CORE_SVE_INT8] == STATS_SENTINEL_OK && m.life[ARM_CORE_SVE_INT8] == 200ULL);
  assert(m.code[ARM_CORE_INS] == STATS_SENTINEL_OK && m.life[ARM_CORE_INS] == 200ULL);
  push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  collect(2, 0, &m); /* group 0 again: 2 collects of wall time since its last active read */
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_OK && m.life[ARM_CORE_FP_DP] == 300ULL);
  assert(m.code[ARM_CORE_SVE_INT16] == STATS_SENTINEL_ROTATED_OUT);
  assert(m.life[ARM_CORE_SVE_INT16] == 200ULL && m.measured[ARM_CORE_SVE_INT16]);
  assert(m.life[ARM_CORE_CYC] == 300ULL && m.life[ARM_CORE_FP_SCALE] == 300ULL);
  arm_core_perf_cleanup();
  fake_perf_reset();
  printf("PASS grace_reduced_g2\n");
}

/* Full, the packaged aarch64 default, at the default interval: cycles and INS always on, the
 * other seven rotate on 5 counters in G = 2 groups with FP_FIXED and FP_SCALE in one group, so
 * both count in the same collects and are rotated out together. */
static void test_grace_full_g2_fixed_scale_cogrouped(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_plan plan;
  struct arm_core_counts m;
  int round, e;

  assert(begin_mode(CPU_COUNTER_MODE_FULL, 1, "1\n", NULL) == 0);
  arm_core_perf_plan(&plan);
  assert(plan.groups == 2 && perf_rotate_groups(perf_rotate_core()) == 2);
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    assert((plan.group[e] == PERF_ROTATE_ALWAYS_ON) == (e == ARM_CORE_CYC || e == ARM_CORE_INS));
  assert(plan.group[ARM_CORE_FP_FIXED] == plan.group[ARM_CORE_FP_SCALE]);
  assert(plan.group[ARM_CORE_SVE_INT8] != plan.group[ARM_CORE_FP_FIXED]);
  /* One perf group: both members follow the same leader fd. */
  assert(call_of(0x80C1, 0)->group_fd == call_of(0x80C0, 0)->group_fd);
  assert(call_of(0x80C1, 0)->group_fd == call_of(0x801C, 0)->rfd);
  for (round = 0; round < 4; round++) {
    push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
    collect(1, 0, &m);
    assert(m.code[ARM_CORE_FP_FIXED] == m.code[ARM_CORE_FP_SCALE]);
    assert(m.code[ARM_CORE_FP_FIXED] ==
           (round % 2 == 0 ? STATS_SENTINEL_OK : STATS_SENTINEL_ROTATED_OUT));
    assert(m.code[ARM_CORE_SVE_INT8] ==
           (round % 2 == 1 ? STATS_SENTINEL_OK : STATS_SENTINEL_ROTATED_OUT));
    assert(m.code[ARM_CORE_CYC] == STATS_SENTINEL_OK && m.code[ARM_CORE_INS] == STATS_SENTINEL_OK);
  }
  assert(m.life[ARM_CORE_FP_FIXED] == 300ULL && m.life[ARM_CORE_FP_SCALE] == 300ULL);
  assert(m.group[ARM_CORE_FP_FIXED] == m.group[ARM_CORE_FP_SCALE]);
  arm_core_perf_cleanup();
  /* A cycle event off the dedicated counter costs a general slot (4 left beside cycles and
   * INS): FIXED and SCALE still share a group, where placing by event index would split them. */
  make_tree("0x00000000410fd4f0\n");
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/events/cpu_cycles", "event=0x0012\n");
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/perf_event_mux_interval_ms", "1\n");
  fake_perf_reset();
  c = cfg();
  assert(arm_core_perf_begin(1, &c) == 0);
  arm_core_perf_plan(&plan);
  assert(plan.groups == 2 && plan.group[ARM_CORE_CYC] == PERF_ROTATE_ALWAYS_ON);
  assert(plan.group[ARM_CORE_FP_FIXED] == plan.group[ARM_CORE_FP_SCALE]);
  arm_core_perf_cleanup();
  fake_perf_reset();
  printf("PASS grace_full_g2_fixed_scale_cogrouped\n");
}

/* No key is DISABLED in any mode: every resolved event opens on every CPU, and within G collects
 * each one reads OK at least once. */
static void test_grace_no_key_disabled_any_mode(void)
{
  static const struct {
    enum cpu_counter_mode mode;
    const char *mux;
  } cases[] = {{CPU_COUNTER_MODE_REDUCED, "1\n"}, {CPU_COUNTER_MODE_REDUCED, "10\n"},
               {CPU_COUNTER_MODE_FULL, "1\n"},    {CPU_COUNTER_MODE_FULL, "10\n"},
               {CPU_COUNTER_MODE_FULL, NULL},     {CPU_COUNTER_MODE_AUTO, "1\n"},
               {CPU_COUNTER_MODE_AUTO, "10\n"},   {CPU_COUNTER_MODE_AUTO, NULL}};
  struct arm_core_counts m;
  size_t k;

  for (k = 0; k < sizeof(cases) / sizeof(cases[0]); k++) {
    unsigned char seen_ok[ARM_CORE_NEVENTS] = {0};
    int round, e, g;

    assert(begin_mode(cases[k].mode, 2, cases[k].mux, NULL) == 0);
    assert(g_fake_perf_n == 2 * ARM_CORE_NEVENTS);
    g = perf_rotate_groups(perf_rotate_core());
    for (round = 0; round < g; round++) {
      push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
      collect(2, 1, &m);
      for (e = 0; e < ARM_CORE_NEVENTS; e++) {
        assert(m.have[e] && m.code[e] != STATS_SENTINEL_DISABLED);
        seen_ok[e] |= m.code[e] == STATS_SENTINEL_OK;
      }
    }
    for (e = 0; e < ARM_CORE_NEVENTS; e++)
      assert(seen_ok[e]);
    arm_core_perf_cleanup();
  }
  fake_perf_reset();
  printf("PASS grace_no_key_disabled_any_mode\n");
}

/* @p mode / @p mux begin's one verdict line into @p line (no unresolved-event lines). */
static void verdict_of(enum cpu_counter_mode mode, const char *mux, char *line, size_t cap)
{
  FILE *f = tmpfile();

  assert(f != NULL);
  assert(begin_mode(mode, 1, mux, f) == 0);
  assert(count_lines(f, "not named in sysfs", NULL, 0) == 0);
  assert(count_lines(f, "arm_core_perf: cpu_counter_mode=", line, cap) == 1);
  arm_core_perf_cleanup();
  fclose(f);
}

/* The begin verdict names the always-on and rotated general events and G. */
static void test_grace_verdict_line_rotated(void)
{
  char line[512];

  verdict_of(CPU_COUNTER_MODE_REDUCED, "1\n", line, sizeof(line));
  assert(strcmp(line, "arm_core_perf: cpu_counter_mode=reduced (requested reduced, interval 1 ms, "
                      "default 1 ms), 8 general events (3 always on, 5 rotated), 6 counters: "
                      "rotated 2") == 0);
  verdict_of(CPU_COUNTER_MODE_FULL, "1\n", line, sizeof(line));
  assert(strcmp(line, "arm_core_perf: cpu_counter_mode=full (requested full, interval 1 ms, "
                      "default 1 ms), 8 general events (1 always on, 7 rotated), 6 counters: "
                      "rotated 2") == 0);
  /* Explicit full with an unreadable interval rotates as at the default. */
  verdict_of(CPU_COUNTER_MODE_FULL, NULL, line, sizeof(line));
  assert(strcmp(line, "arm_core_perf: cpu_counter_mode=full (requested full, interval unknown "
                      "ms, default 1 ms), 8 general events (1 always on, 7 rotated), 6 counters: "
                      "rotated 2") == 0);
  fake_perf_reset();
  printf("PASS grace_verdict_line_rotated\n");
}

/* Full with a raised mux interval (explicit full reads it; auto resolves full from it) opens the
 * whole set ungrouped and enabled: G = 1, no ROTATED_OUT, verdict "opened". A core with an unknown
 * counter count opens its events the same way. */
static void test_grace_full_raised_interval_opens_whole(void)
{
  static const enum cpu_counter_mode modes[2] = {CPU_COUNTER_MODE_FULL, CPU_COUNTER_MODE_AUTO};
  struct arm_core_perf_cfg c;
  struct arm_core_plan plan;
  struct arm_core_counts m;
  char line[512];
  FILE *f;
  int k, i, round, e;

  for (k = 0; k < 2; k++) {
    assert(begin_mode(modes[k], 1, "10\n", NULL) == 0);
    assert(arm_core_perf_mode() == CPU_COUNTER_MODE_FULL);
    assert(g_fake_perf_n == ARM_CORE_NEVENTS);
    for (i = 0; i < g_fake_perf_n; i++)
      assert(g_fake_perf_calls[i].group_fd == -1 &&
             !(g_fake_perf_calls[i].read_format & PERF_FORMAT_GROUP) &&
             g_fake_perf_calls[i].enabled);
    arm_core_perf_plan(&plan);
    assert(plan.groups == 1 && perf_rotate_groups(perf_rotate_core()) == 1);
    for (e = 0; e < ARM_CORE_NEVENTS; e++)
      assert(plan.group[e] == PERF_ROTATE_ALWAYS_ON);
    for (round = 0; round < 2; round++) {
      push_collect(100, COLLECT_NS, COLLECT_NS, 750);
      collect(1, 0, &m);
      for (e = 0; e < ARM_CORE_NEVENTS; e++)
        assert(m.code[e] == STATS_SENTINEL_OK);
    }
    arm_core_perf_cleanup();
  }
  verdict_of(CPU_COUNTER_MODE_FULL, "10\n", line, sizeof(line));
  assert(strcmp(line, "arm_core_perf: cpu_counter_mode=full (requested full, interval 10 ms, "
                      "default 1 ms), 8 general events (8 always on, 0 rotated), 6 counters: "
                      "opened") == 0);
  /* Unknown core (no MIDR row): no counter count, nothing to plan. */
  make_tree("0x00000000410fd400\n");
  fake_perf_reset();
  f = tmpfile();
  assert(f != NULL);
  c = cfg();
  c.mode = CPU_COUNTER_MODE_REDUCED;
  monitor_log_set_stream(f);
  assert(arm_core_perf_begin(1, &c) == 0);
  monitor_log_set_stream(NULL);
  assert(perf_rotate_groups(perf_rotate_core()) == 1);
  assert(count_lines(f, "arm_core_perf: cpu_counter_mode=", line, sizeof(line)) == 1);
  assert(strstr(line, "1 general events (1 always on, 0 rotated), unknown counters: opened") !=
         NULL);
  arm_core_perf_cleanup();
  fclose(f);
  fake_perf_reset();
  printf("PASS grace_full_raised_interval_opens_whole\n");
}

/* Reduced with an outside holder (general events at 25%): FP_FIXED / FP_SCALE PMU_CONTENDED from
 * the first measured collect, instructions keep OK; recovery after the hold. Full with the same
 * holder only reports ENTER. */
static void test_contention_gates_flop_events(void)
{
  struct arm_core_counts m;

  assert(begin_mode(CPU_COUNTER_MODE_REDUCED, 1, "1\n", NULL) == 0);
  push_collect(0, 0, 0, 0);
  arm_core_perf_collect_cpu(0, &m);
  assert(arm_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  push_collect(100, COLLECT_NS, COLLECT_NS, 250);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_PMU_CONTENDED);
  assert(m.code[ARM_CORE_FP_SCALE] == STATS_SENTINEL_PMU_CONTENDED);
  assert(m.code[ARM_CORE_INS] == STATS_SENTINEL_OK && m.code[ARM_CORE_CYC] == STATS_SENTINEL_OK);
  assert(arm_core_perf_contention_tick() == PMU_CONTENTION_ENTER);
  push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_PMU_CONTENDED); /* inside the hold */
  arm_core_perf_contention_tick();
  g_now_ns = 61LL * 1000000000LL;
  push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_OK);
  assert(arm_core_perf_contention_tick() == PMU_CONTENTION_LEAVE);
  arm_core_perf_cleanup();

  assert(begin_mode(CPU_COUNTER_MODE_FULL, 1, "1\n", NULL) == 0);
  push_collect(0, 0, 0, 0);
  arm_core_perf_collect_cpu(0, &m);
  push_collect(100, COLLECT_NS, COLLECT_NS, 200);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_OK);
  assert(arm_core_perf_contention_tick() == PMU_CONTENTION_ENTER);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* Self-rotation alone on a quiet node (full and reduced, every counting event at 100%) is no
 * contention: no ENTER, never PMU_CONTENDED, FP_FIXED OK or ROTATED_OUT. */
static void test_self_rotation_no_warn(void)
{
  struct arm_core_counts m;
  int i, round;

  for (round = 0; round < 2; round++) {
    assert(begin_mode(round == 0 ? CPU_COUNTER_MODE_FULL : CPU_COUNTER_MODE_REDUCED, 1, "1\n",
                      NULL) == 0);
    for (i = 0; i < 20; i++) {
      push_collect(100, COLLECT_NS, COLLECT_NS, COLLECT_NS);
      collect(1, 0, &m);
      assert(m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_OK ||
             (round == 0 && m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_ROTATED_OUT));
      assert(arm_core_perf_contention_tick() == PMU_CONTENTION_NONE);
    }
    arm_core_perf_cleanup();
  }
  fake_perf_reset();
}

/* One collect of CPU 0 with an outside holder leaving the general events @p gen_run of
 * COLLECT_NS (the cycle event all of it), the rotation step and the node tick; the tick's WARN
 * (stdout in DEBUG builds) goes to @p log when not NULL. */
static enum pmu_contention_change holder_tick(uint64_t gen_run, struct arm_core_counts *m,
                                              FILE *log)
{
  enum pmu_contention_change ch;
  int saved = -1;

  push_collect(100, COLLECT_NS, COLLECT_NS, gen_run);
  collect(1, 0, m);
  if (log != NULL) {
    fflush(stdout);
    saved = dup(1);
    assert(saved >= 0 && dup2(fileno(log), 1) == 1);
  }
  ch = arm_core_perf_contention_tick();
  if (log != NULL) {
    fflush(stdout);
    assert(dup2(saved, 1) == 1);
    close(saved);
  }
  return ch;
}

/* Begins Grace in @p mode on one CPU with its seeding (unmeasured) collect; clears a pending
 * header request. @return the fds open. */
static int begin_holder(enum cpu_counter_mode mode)
{
  struct arm_core_counts m;

  assert(begin_mode(mode, 1, "1\n", NULL) == 0);
  push_collect(0, 0, 0, 0);
  arm_core_perf_collect_cpu(0, &m);
  assert(arm_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  (void)stats_format_take_header_request();
  return g_fake_perf_n;
}

/* The packaged full beside a holder at @p gen_run: ENTER, no re-plan (no reopen, no header, G 2),
 * full never gates (FP_FIXED / FP_SCALE keep the scaled estimate), and the ENTER WARN names the
 * counter time the monitor loses. */
static void assert_full_holder_keeps_plan(uint64_t gen_run)
{
  struct arm_core_counts m;
  struct arm_core_plan plan;
  unsigned long long last = 0;
  FILE *log = tmpfile();
  int n_open, t, i, e;

  assert(log != NULL);
  n_open = begin_holder(CPU_COUNTER_MODE_FULL);
  assert(holder_tick(gen_run, &m, log) == PMU_CONTENTION_ENTER);
  for (t = 0; t < 6; t++) {
    assert(holder_tick(gen_run, &m, NULL) == PMU_CONTENTION_NONE);
    for (e = ARM_CORE_FP_FIXED; e <= ARM_CORE_FP_SCALE; e++)
      assert(m.code[e] == STATS_SENTINEL_OK || m.code[e] == STATS_SENTINEL_ROTATED_OUT);
    assert(m.life[ARM_CORE_FP_FIXED] >= last);
    last = m.life[ARM_CORE_FP_FIXED];
  }
  assert(last > 0);
  arm_core_perf_plan(&plan);
  assert(plan.groups == 2 && perf_rotate_groups(perf_rotate_core()) == 2);
  assert(g_fake_perf_n == n_open);
  for (i = 0; i < n_open; i++)
    assert(!fake_perf_closed(i));
  assert(!arm_core_perf_take_replan() && !stats_format_take_header_request());
#ifdef DEBUG
  assert(count_lines(log,
                     "cpu_counter_mode full keeps its counter plan beside the holder: the "
                     "monitor shares counters with it and loses counter time",
                     NULL, 0) == 1);
#endif
  fclose(log);
  arm_core_perf_cleanup();
  fake_perf_reset();
}

/* GB200: nvidia-powerd leaves the general events 22% (m = 6, s = 0.22: 6 + 6 - 27 < 1), so the
 * holder alone overflows the counters; the packaged full keeps its plan and never gates. */
static void test_grace_full_holder_overflow_no_gate_no_replan(void)
{
  assert_full_holder_keeps_plan(220);
  printf("PASS grace_full_holder_overflow_no_gate_no_replan\n");
}

/* A holder that leaves a budget (s = 2/3: 3 of 6, a re-plan in reduced) does not re-plan the
 * packaged full either. */
static void test_grace_full_holder_data_loss_no_replan(void)
{
  assert_full_holder_keeps_plan(667);
  printf("PASS grace_full_holder_data_loss_no_replan\n");
}

/* Reduced with a holder at 2/3 (m = 6, s = 2/3: budget 3): the gate covers FP_FIXED / FP_SCALE
 * only; the re-plan keeps cycles and instructions always on and rotates the rest (FIXED and
 * SCALE together) in 4 groups; the reopen asks for a header; after the gap collect the gate
 * carries over and FIXED / SCALE stay PMU_CONTENDED, also while rotated out, while no other event
 * ever is. */
static void test_grace_reduced_holder_gate_flop_total_only(void)
{
  struct arm_core_counts m;
  struct arm_core_plan plan;
  int t, e;

  (void)begin_holder(CPU_COUNTER_MODE_REDUCED);
  assert(holder_tick(667, &m, NULL) == PMU_CONTENTION_ENTER);
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    assert((m.code[e] == STATS_SENTINEL_PMU_CONTENDED) ==
           (e == ARM_CORE_FP_FIXED || e == ARM_CORE_FP_SCALE));
  arm_core_perf_plan(&plan);
  assert(plan.groups == 4 && perf_rotate_groups(perf_rotate_core()) == 4);
  assert(plan.group[ARM_CORE_CYC] == PERF_ROTATE_ALWAYS_ON);
  assert(plan.group[ARM_CORE_INS] == PERF_ROTATE_ALWAYS_ON);
  assert(plan.group[ARM_CORE_FP_FIXED] >= 0);
  assert(plan.group[ARM_CORE_FP_FIXED] == plan.group[ARM_CORE_FP_SCALE]);
  assert(arm_core_perf_take_replan() == 1 && arm_core_perf_take_replan() == 0);
  assert(stats_format_take_header_request() == 1);
  collect(1, 0, &m); /* the gap collect: nothing read */
  assert(arm_core_perf_contention_tick() == PMU_CONTENTION_NONE);
  for (e = 0; e < ARM_CORE_NEVENTS; e++)
    assert(m.code[e] == STATS_SENTINEL_READ_FAILED);
  for (t = 0; t < 8; t++) {
    assert(holder_tick(667, &m, NULL) == PMU_CONTENTION_NONE);
    for (e = 0; e < ARM_CORE_NEVENTS; e++)
      assert((m.code[e] == STATS_SENTINEL_PMU_CONTENDED) ==
             (e == ARM_CORE_FP_FIXED || e == ARM_CORE_FP_SCALE));
  }
  arm_core_perf_cleanup();
  fake_perf_reset();
  printf("PASS grace_reduced_holder_gate_flop_total_only\n");
}

/* Auto by the x86 rule on the armv8_pmuv3 PMU's own interval: full only above the default;
 * unreadable -> reduced. An unknown core in reduced keeps its unresolved events NOT_PRESENT. */
static void test_mode_auto_rule_and_unknown_core(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_counts m;

  make_tree("0x00000000410fd4f0\n");
  c = cfg();
  c.mode = CPU_COUNTER_MODE_AUTO;
  assert(arm_core_perf_resolve_mode(&c) == CPU_COUNTER_MODE_REDUCED); /* no file */
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/perf_event_mux_interval_ms", "1\n");
  assert(arm_core_perf_resolve_mode(&c) == CPU_COUNTER_MODE_REDUCED);
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/perf_event_mux_interval_ms", "10\n");
  assert(arm_core_perf_resolve_mode(&c) == CPU_COUNTER_MODE_FULL);
  c.tick_ns = 10000000LL; /* 10 ms tick: 10 ms is the default, not above it */
  assert(arm_core_perf_resolve_mode(&c) == CPU_COUNTER_MODE_REDUCED);
  c.mode = CPU_COUNTER_MODE_FULL;
  assert(arm_core_perf_resolve_mode(&c) == CPU_COUNTER_MODE_FULL);
  assert(arm_core_perf_resolve_mode(NULL) == CPU_COUNTER_MODE_REDUCED ||
         arm_core_perf_resolve_mode(NULL) == CPU_COUNTER_MODE_FULL);

  make_tree("0x00000000410fd400\n"); /* no table row: only cycles and instructions resolve */
  fake_perf_reset();
  c = cfg();
  c.mode = CPU_COUNTER_MODE_REDUCED;
  assert(arm_core_perf_begin(1, &c) == 0);
  arm_core_perf_collect_cpu(0, &m);
  assert(m.code[ARM_CORE_FP_FIXED] == STATS_SENTINEL_NOT_PRESENT);
  assert(m.code[ARM_CORE_FP_DP] == STATS_SENTINEL_NOT_PRESENT);
  arm_core_perf_cleanup();
  fake_perf_reset();
}
static void test_begin_fails_soft(void)
{
  struct arm_core_perf_cfg c;
  struct arm_core_counts m;

  /* Every open fails: -1, not ready, collect gives zeros. */
  make_tree("0x00000000410fd400\n");
  fake_perf_reset();
  fake_perf_fail(0x11, -1);
  c = cfg();
  fake_sysfs_write(g_root, "devices/armv8_pmuv3_0/events/inst_retired", "event=0x0011\n");
  assert(arm_core_perf_begin(2, &c) == -1);
  assert(!arm_core_perf_ready());
  arm_core_perf_collect_cpu(0, &m);
  assert(!m.have[ARM_CORE_CYC]);
  /* No PMU and bad CPU count. */
  fake_perf_reset();
  assert(arm_core_perf_begin(0, &c) == -1);
  fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_dev, sizeof(g_dev), "%s/devices", g_root);
  assert(arm_core_perf_begin(2, &c) == -1);
  arm_core_perf_cleanup(); /* idempotent */
  assert(arm_core_perf_event_name(ARM_CORE_FP_HP) != NULL);
  assert(strcmp(arm_core_perf_event_name(ARM_CORE_FP_HP), "fp_hp_spec") == 0);
  assert(arm_core_perf_event_name(ARM_CORE_NEVENTS) == NULL);
  assert(arm_core_perf_event_name(-1) == NULL);
}

int main(void)
{
  fake_sysfs_init(g_root, sizeof(g_root));
  test_read_midr_sysfs_then_cpuinfo();
  test_resolve_neoverse_v2_table();
  test_resolve_unknown_midr_only_named_events();
  test_begin_collect_scaled_lifetimes();
  test_event_sentinel_codes();
  test_one_event_failing_leaves_others();
  test_sharing_self_rotation_solo_share_one();
  test_sharing_kernel_multiplexed_whole_set();
  test_sharing_outside_holder();
  test_sharing_unknown_midr_no_solo();
  test_sharing_no_sample_publishes_nothing();
  test_unknown_midr_counts_only_cyc_ins();
  test_grace_reduced_g2();
  test_grace_full_g2_fixed_scale_cogrouped();
  test_grace_no_key_disabled_any_mode();
  test_grace_verdict_line_rotated();
  test_grace_full_raised_interval_opens_whole();
  test_mode_auto_rule_and_unknown_core();
  test_contention_gates_flop_events();
  test_self_rotation_no_warn();
  test_grace_full_holder_overflow_no_gate_no_replan();
  test_grace_full_holder_data_loss_no_replan();
  test_grace_reduced_holder_gate_flop_total_only();
  test_begin_fails_soft();
  fake_sysfs_rm(g_root);
  printf("test_arm_core_perf passed\n");
  return 0;
}

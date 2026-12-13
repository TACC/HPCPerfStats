/* x86_core_perf sentinel bridge: a key's lifetime bridges a READ_FAILED gap exactly (the next
 * good delta spans the gap), a re-seed or an unscheduled interval adds nothing, the reader's
 * lifetime never drops or wraps (W=48 masking is the publisher's job), the published weighted
 * fp_ops_retired bridges a gap like its events, and a rotated-out key's ROTATED_OUT gap is
 * bridged by its group's next wall-scaled read. */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "cpu_counter_metrics_x86_publish.h"
#include "perf_util_rotate.h"
#include "schema.h"
#include "test_fake_perf.h"
#include "test_stats_missing_stub.h"
#include "test_stats_stub.h"
#include "x86_core_perf.h"

#define CPU_TYPE 4
#define WRAP48 (1ULL << 48)

static char g_root[512];
static char g_dev[600];
static char g_wd[600];
static struct stats g_dummy_stats;

void stats_set(struct stats *stats, const char *key, unsigned long long val)
{
  test_stats_set_stub(stats, key, val);
}

/* The publisher's schema setter; this test publishes values only. */
int schema_set_rotation_groups(struct schema *sc, const char *key, unsigned int g)
{
  (void)sc;
  (void)key;
  (void)g;
  return 0;
}

static void set_hooks(struct x86_core_perf_cfg *c)
{
  c->hooks.open = fake_perf_open_group;
  c->hooks.ioctl = fake_perf_ioctl;
  c->hooks.now_ns = fake_clock_ns;
}

/* AMD Genoa tree, one CPU; returns the fake call index of the cycles counter (raw 0x76). */
static int begin_genoa(void)
{
  struct x86_core_perf_cfg c;
  int cyc;

  fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_dev, sizeof(g_dev), "%s/devices", g_root);
  snprintf(g_wd, sizeof(g_wd), "%s/nmi_watchdog", g_root);
  fake_sysfs_write(g_root, "devices/cpu/type", "4\n");
  fake_sysfs_write(g_root, "devices/cpu/format/event", "config:0-7,32-35\n");
  fake_sysfs_write(g_root, "devices/cpu/format/umask", "config:8-15\n");
  fake_sysfs_write(g_root, "devices/cpu/events/instructions", "event=0xc0\n");
  fake_sysfs_write(g_root, "devices/cpu/events/cpu-cycles", "event=0x76\n");
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "1\n");
  fake_sysfs_write(g_root, "nmi_watchdog", "1\n");
  memset(&c, 0, sizeof(c));
  c.devices_dir = g_dev;
  set_hooks(&c);
  c.mode = CPU_COUNTER_MODE_FULL;
  c.nmi_watchdog_path = g_wd;
  c.tick_ns = 1000000LL;
  c.contention.proc_root = g_dev; /* holder scan on the fake tree, never the host /proc */
  fake_perf_reset();
  assert(x86_core_perf_begin(1, AMD_GENOA, &c) == 0);
  cyc = fake_perf_find(CPU_TYPE, 0x76, 0);
  assert(cyc >= 0);
  return cyc;
}

/* Pushes one cumulative sample for @p idx and collects CPU 0 into @p m. */
static void tick(int idx, uint64_t value, uint64_t enabled, uint64_t running,
                 struct x86_core_counts *m)
{
  fake_perf_push(idx, value, enabled, running);
  x86_core_perf_collect_cpu(0, m);
}

/* Three failed reads, then success: the delta after the gap carries the gap's activity. */
static void test_read_failure_gap_bridges(void)
{
  struct x86_core_counts m;
  unsigned long long before;
  int cyc = begin_genoa(), i;

  tick(cyc, 0, 0, 0, &m); /* seed */
  tick(cyc, 1000, 1000, 1000, &m);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_OK && m.life[X86_CORE_CYCLES] == 1000ULL);
  before = m.life[X86_CORE_CYCLES];
  for (i = 0; i < 3; i++) { /* nothing pushed: the read fails */
    x86_core_perf_collect_cpu(0, &m);
    assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_READ_FAILED);
    assert(m.have[X86_CORE_CYCLES] && m.life[X86_CORE_CYCLES] == before);
  }
  /* 4 intervals of 1000 cycles each (3 in the gap), half multiplexed: 2000 x 4000 / 2000. */
  tick(cyc, 3000, 5000, 3000, &m);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_OK);
  assert(m.life[X86_CORE_CYCLES] == before + 4000ULL);
  assert(m.pmu_enabled_ns >= 5000ULL); /* the gap's enabled time is not lost either */
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* A counter going backwards re-seeds: COUNTER_RESET adds 0, life never drops, and the next
 * delta counts from the new base. */
static void test_reseed_adds_zero(void)
{
  struct x86_core_counts m;
  unsigned long long before;
  int cyc = begin_genoa();

  tick(cyc, 0, 0, 0, &m);
  tick(cyc, 5000, 1000, 1000, &m);
  before = m.life[X86_CORE_CYCLES];
  assert(before == 5000ULL);
  tick(cyc, 10, 2000, 2000, &m);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_COUNTER_RESET);
  assert(m.life[X86_CORE_CYCLES] == before);
  tick(cyc, 60, 3000, 3000, &m);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_OK && m.life[X86_CORE_CYCLES] == before + 50);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* Enabled but never on a counter: NOT_SCHEDULED, nothing added (activity unmeasured). */
static void test_not_scheduled_adds_zero(void)
{
  struct x86_core_counts m;
  int cyc = begin_genoa();

  tick(cyc, 0, 0, 0, &m);
  tick(cyc, 700, 1000, 1000, &m);
  tick(cyc, 700, 2000, 1000, &m);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_NOT_SCHEDULED);
  assert(m.life[X86_CORE_CYCLES] == 700ULL);
  tick(cyc, 900, 3000, 2000, &m); /* running again: 200 x 1000 / 1000 */
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_OK && m.life[X86_CORE_CYCLES] == 900ULL);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* The reader's lifetime is 64-bit: it passes 2^48 without wrapping or masking. */
static void test_life_grows_past_2_pow_48(void)
{
  struct x86_core_counts m;
  int cyc = begin_genoa();

  tick(cyc, 0, 0, 0, &m);
  tick(cyc, WRAP48 - 10, 1000, 1000, &m);
  assert(m.life[X86_CORE_CYCLES] == WRAP48 - 10);
  tick(cyc, WRAP48 + 5, 2000, 2000, &m);
  assert(m.code[X86_CORE_CYCLES] == STATS_SENTINEL_OK);
  assert(m.life[X86_CORE_CYCLES] == WRAP48 + 5);
  tick(cyc, 2 * WRAP48 + 5, 3000, 3000, &m);
  assert(m.life[X86_CORE_CYCLES] == 2 * WRAP48 + 5);
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* Publishes CPU 0 of the open reader; returns fp_ops_retired (0 when unset) and its code. */
static unsigned long long publish_fp_ops(unsigned int *code)
{
  struct test_stats_stub stub;
  struct x86_core_counts m;
  unsigned long long val = 0;

  x86_core_perf_collect_cpu(0, &m);
  test_stats_stub_reset(&stub);
  test_stats_stub_bind(&stub);
  test_stats_missing_reset();
  publish_x86_measured_stats(&g_dummy_stats, &m, 0);
  test_stats_stub_unbind();
  test_stats_stub_find(&stub, "fp_ops_retired", &val);
  *code = test_stats_missing_code("fp_ops_retired");
  return val;
}

/* Intel reduced: one FLOP event fails three reads; fp_ops_retired emits READ_FAILED meanwhile and the
 * next good read adds the whole gap's weighted FLOPs (no partial sums, no loss). */
static void test_weighted_total_bridges_gap(void)
{
  static const uint64_t flop_cfg[5] = {0x03c7, 0x04c7, 0x18c7, 0x60c7, 0x80c7};
  struct x86_core_perf_cfg c;
  unsigned long long before, after;
  unsigned int code;
  int idx[5], k, i;

  fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_dev, sizeof(g_dev), "%s/devices", g_root);
  snprintf(g_wd, sizeof(g_wd), "%s/nmi_watchdog", g_root);
  fake_sysfs_write(g_root, "devices/cpu/type", "4\n");
  fake_sysfs_write(g_root, "devices/cpu/format/event", "config:0-7,32-35\n");
  fake_sysfs_write(g_root, "devices/cpu/format/umask", "config:8-15\n");
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "1\n");
  fake_sysfs_write(g_root, "nmi_watchdog", "1\n");
  memset(&c, 0, sizeof(c));
  c.devices_dir = g_dev;
  set_hooks(&c);
  c.mode = CPU_COUNTER_MODE_REDUCED;
  c.nmi_watchdog_path = g_wd;
  c.tick_ns = 1000000LL;
  c.contention.proc_root = g_dev; /* holder scan on the fake tree, never the host /proc */
  fake_perf_reset();
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, &c) == 0);
  for (k = 0; k < 5; k++) {
    idx[k] = fake_perf_find(CPU_TYPE, flop_cfg[k], 0);
    assert(idx[k] >= 0);
  }
  for (i = 0; i < g_fake_perf_n; i++) /* the always-on fds; rotated groups are not read here */
    if (!(g_fake_perf_calls[i].read_format & PERF_FORMAT_GROUP))
      fake_perf_push(i, 0, 0, 0);
  (void)publish_fp_ops(&code); /* empty first interval */
  for (k = 0; k < 5; k++)
    fake_perf_push(idx[k], 100, 1000, 1000);
  before = publish_fp_ops(&code);
  assert(code == 0 && before == 100ULL * (1 + 2 + 4 + 8 + 16));
  for (i = 0; i < 3; i++) { /* 0x18c7 fails three reads, the others keep counting */
    for (k = 0; k < 5; k++) {
      if (k != 2)
        fake_perf_push(idx[k], 100ULL * (i + 2), 1000ULL * (i + 2), 1000ULL * (i + 2));
    }
    assert(publish_fp_ops(&code) == 0 && code == STATS_SENTINEL_READ_FAILED);
  }
  for (k = 0; k < 5; k++)
    fake_perf_push(idx[k], 500, 5000, 5000);
  after = publish_fp_ops(&code);
  assert(code == 0);
  assert(after == before + 400ULL * (1 + 2 + 4 + 8 + 16)); /* 4 intervals of 100 per event */
  x86_core_perf_cleanup();
  fake_perf_reset();
}

/* Publishes CPU 0 of the open reader; returns @p key (0 when unset) and its code. */
static unsigned long long publish_key(const char *key, unsigned int *code)
{
  struct test_stats_stub stub;
  struct x86_core_counts m;
  unsigned long long val = 0;

  x86_core_perf_collect_cpu(0, &m);
  test_stats_stub_reset(&stub);
  test_stats_stub_bind(&stub);
  test_stats_missing_reset();
  publish_x86_measured_stats(&g_dummy_stats, &m, 0);
  test_stats_stub_unbind();
  test_stats_stub_find(&stub, key, &val);
  *code = test_stats_missing_code(key);
  perf_rotate_step(perf_rotate_core());
  return val;
}

/* Intel reduced, watchdog on (G = 3; group 0 = scalar double + scalar single): the scalar double
 * key publishes ROTATED_OUT on the two collects its group is not counting, and its next read is
 * scaled by the wall time since its previous one, so the bridged lifetime counts every collect. */
static void test_rotated_out_bridges_wall_scaled(void)
{
  struct x86_core_perf_cfg c;
  const char *key = "fp_arith_inst_retired_scalar_double";
  unsigned int code;
  uint64_t vals[2];
  int lead, t;

  fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  snprintf(g_dev, sizeof(g_dev), "%s/devices", g_root);
  snprintf(g_wd, sizeof(g_wd), "%s/nmi_watchdog", g_root);
  fake_sysfs_write(g_root, "devices/cpu/type", "4\n");
  fake_sysfs_write(g_root, "devices/cpu/format/event", "config:0-7,32-35\n");
  fake_sysfs_write(g_root, "devices/cpu/format/umask", "config:8-15\n");
  fake_sysfs_write(g_root, "devices/cpu/perf_event_mux_interval_ms", "1\n");
  fake_sysfs_write(g_root, "nmi_watchdog", "1\n");
  memset(&c, 0, sizeof(c));
  c.devices_dir = g_dev;
  set_hooks(&c);
  c.mode = CPU_COUNTER_MODE_REDUCED;
  c.nmi_watchdog_path = g_wd;
  c.tick_ns = 1000000LL;
  c.contention.proc_root = g_dev;
  fake_perf_reset();
  fake_clock_set(0);
  assert(x86_core_perf_begin(1, SAPPHIRE_RAPIDS, &c) == 0);
  assert(perf_rotate_groups(perf_rotate_core()) == 3);
  lead = fake_perf_find(CPU_TYPE, 0x01c7, 0);
  assert(lead >= 0 && (g_fake_perf_calls[lead].read_format & PERF_FORMAT_GROUP));
  /* 100 scalar doubles per 1000 ns collect; the group counts collects 1 and 4. */
  fake_clock_set(1000);
  vals[0] = 100;
  vals[1] = 0;
  fake_perf_push_group(lead, 2, 1000, 1000, vals);
  assert(publish_key(key, &code) == 100ULL && code == 0);
  for (t = 2; t <= 3; t++) {
    fake_clock_set(1000ULL * (uint64_t)t);
    assert(publish_key(key, &code) == 0 && code == STATS_SENTINEL_ROTATED_OUT);
  }
  fake_clock_set(4000);
  vals[0] = 200; /* 100 more counted in the one active collect */
  fake_perf_push_group(lead, 2, 2000, 2000, vals);
  assert(publish_key(key, &code) == 400ULL && code == 0); /* 100 x (4000 - 1000) / 1000 */
  x86_core_perf_cleanup();
  fake_perf_reset();
}

int main(void)
{
  fake_sysfs_init(g_root, sizeof(g_root));
  test_read_failure_gap_bridges();
  test_reseed_adds_zero();
  test_not_scheduled_adds_zero();
  test_life_grows_past_2_pow_48();
  test_weighted_total_bridges_gap();
  test_rotated_out_bridges_wall_scaled();
  fake_sysfs_rm(g_root);
  printf("test_x86_core_perf_bridge passed\n");
  return 0;
}

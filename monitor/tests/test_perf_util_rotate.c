/* perf_util_rotate on the fake perf layer: first-fit-decreasing partition with composites,
 * grouped open (disabled, PERF_FORMAT_GROUP, zero-seeded), group reads with wall-time scaling,
 * ROTATED_OUT for groups not counting, the global rotation step, ioctl failures (never two
 * groups enabled) and reopen. Built with -DDEBUG so the ioctl fault points are live. Every case
 * prints one "PASS <case>" line. */
#include <assert.h>
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include "perf_util_rotate.h"
#include "test_fake_perf.h"

#define PMU_TYPE 4
#define W48 (1ULL << 48)

static const struct perf_rotate_hooks g_hooks = {fake_perf_open_group, fake_perf_ioctl,
                                                 fake_clock_ns};

static const char *g_forced_point; /* stats_fault_forced fails this point while set */

int stats_fault_forced(const char *point, const char *subject, int *err)
{
  (void)subject;
  if (g_forced_point == NULL || strcmp(point, g_forced_point) != 0)
    return 0;
  if (err != NULL)
    *err = EIO;
  return 1;
}

static void pass(const char *name)
{
  printf("PASS %s\n", name);
}

/* @p n events with raw configs 0x100 + i on PMU_TYPE. */
static void make_attrs(struct perf_event_attr *attrs, size_t n)
{
  for (size_t i = 0; i < n; i++)
    perf_attr_raw(&attrs[i], PMU_TYPE, 0x100 + i);
}

static int call_of(size_t event, int cpu)
{
  return fake_perf_find(PMU_TYPE, 0x100 + event, cpu);
}

/* Bytes waiting in the pipe of call @p idx (unread samples). */
static int unread_bytes(int idx)
{
  int n = -1;

  assert(ioctl(g_fake_perf_calls[idx].rfd, FIONREAD, &n) == 0);
  return n;
}

static void push1(size_t event, int cpu, uint64_t value, uint64_t en, uint64_t run)
{
  fake_perf_push_group(call_of(event, cpu), 1, en, run, &value);
}

/* Intel reduced, watchdog on: cycles (1 slot) and instr (fixed) and the five reduced FLOP events
 * always on (6 slots); six per-width umasks rotate on the 2 slots left: G = 3. */
static void partition_ffd_intel_reduced_wd_on(void)
{
  struct perf_rotate_event ev[13];
  int grp[13];
  int per_group[3] = {0, 0, 0};

  memset(ev, 0, sizeof(ev));
  ev[0] = (struct perf_rotate_event){1, 0, 1}; /* cycles on a general slot */
  ev[1] = (struct perf_rotate_event){0, 0, 1}; /* instructions, fixed counter */
  for (int i = 2; i < 7; i++)
    ev[i] = (struct perf_rotate_event){1, 0, 1};
  for (int i = 7; i < 13; i++)
    ev[i] = (struct perf_rotate_event){1, 0, 0};
  assert(perf_rotate_partition(ev, 13, 8, grp) == 3);
  for (int i = 0; i < 7; i++)
    assert(grp[i] == PERF_ROTATE_ALWAYS_ON);
  for (int i = 7; i < 13; i++)
    per_group[grp[i]]++;
  assert(per_group[0] == 2 && per_group[1] == 2 && per_group[2] == 2);
  /* Ties keep event order: lowest index first. */
  assert(grp[7] == 0 && grp[8] == 0 && grp[9] == 1 && grp[10] == 1);
  pass("partition_ffd_intel_reduced_wd_on");
}

/* Watchdog off: cycles moves to its fixed counter, 3 slots left for the six: G = 2. */
static void partition_ffd_intel_reduced_wd_off(void)
{
  struct perf_rotate_event ev[13];
  int grp[13];

  memset(ev, 0, sizeof(ev));
  ev[0] = (struct perf_rotate_event){0, 0, 1};
  ev[1] = (struct perf_rotate_event){0, 0, 1};
  for (int i = 2; i < 7; i++)
    ev[i] = (struct perf_rotate_event){1, 0, 1};
  for (int i = 7; i < 13; i++)
    ev[i] = (struct perf_rotate_event){1, 0, 0};
  assert(perf_rotate_partition(ev, 13, 8, grp) == 2);
  assert(grp[7] == 0 && grp[8] == 0 && grp[9] == 0);
  assert(grp[10] == 1 && grp[11] == 1 && grp[12] == 1);
  pass("partition_ffd_intel_reduced_wd_off");
}

/* A composite whose members fit together shares one group, even when FFD by single slots
 * would have split it. */
static void partition_composite_cogrouped(void)
{
  struct perf_rotate_event ev[5] = {
      {1, 0, 0}, /* a */
      {1, 7, 0}, /* composite 7, first member */
      {1, 0, 0}, /* b */
      {1, 0, 0}, /* c */
      {1, 7, 0}, /* composite 7, second member */
  };
  int grp[5];

  assert(perf_rotate_partition(ev, 5, 3, grp) == 2);
  /* The bundle (2 slots) is placed first, then a with it; b and c fill group 1. */
  assert(grp[1] == grp[4]);
  assert(grp[1] == 0 && grp[0] == 0 && grp[2] == 1 && grp[3] == 1);
  pass("partition_composite_cogrouped");
}

/* A composite that does not fit one group is placed member by member. */
static void partition_composite_split_when_too_big(void)
{
  struct perf_rotate_event ev[3] = {
      {2, 3, 0},
      {2, 3, 0},
      {1, 0, 0},
  };
  int grp[3];

  assert(perf_rotate_partition(ev, 3, 3, grp) == 2);
  assert(grp[0] == 0 && grp[1] == 1 && grp[2] == 0);
  /* One event larger than the capacity, or no capacity at all, cannot be placed. */
  ev[2].slots = 4;
  assert(perf_rotate_partition(ev, 3, 3, grp) == -1);
  ev[2] = (struct perf_rotate_event){3, 0, 1};
  assert(perf_rotate_partition(ev, 3, 3, grp) == -1);
  assert(perf_rotate_partition(NULL, 3, 3, grp) == -1);
  assert(perf_rotate_partition(ev, 3, 3, NULL) == -1);
  pass("partition_composite_split_when_too_big");
}

/* Zen5, watchdog on, 5 free: the FLOP total (2) always on; cycles, instr, PD (2) and SD (2) on
 * 3: PD + SD (4) cannot share, so {PD, cycles}, {SD, instr}: G = 2. */
static void partition_zen5_wd_on(void)
{
  struct perf_rotate_event ev[5] = {
      {2, 0, 1}, /* FLOP total, paired */
      {1, 0, 0}, /* cycles */
      {1, 0, 0}, /* instructions */
      {2, 1, 0}, /* PD, composite amd_fp_dp_ops */
      {2, 1, 0}, /* SD */
  };
  int grp[5];

  assert(perf_rotate_partition(ev, 5, 5, grp) == 2);
  assert(grp[0] == PERF_ROTATE_ALWAYS_ON);
  assert(grp[3] == 0 && grp[1] == 0);
  assert(grp[4] == 1 && grp[2] == 1);
  pass("partition_zen5_wd_on");
}

/* Nothing rotates, or every rotated event fits one group: G = 1. */
static void partition_everything_fits_g1(void)
{
  struct perf_rotate_event ev[4] = {{1, 0, 1}, {1, 0, 0}, {1, 0, 0}, {2, 0, 0}};
  struct perf_rotate_event all_on[2] = {{1, 0, 1}, {0, 0, 1}};
  int grp[4];

  assert(perf_rotate_partition(ev, 4, 6, grp) == 1);
  assert(grp[0] == PERF_ROTATE_ALWAYS_ON && grp[1] == 0 && grp[2] == 0 && grp[3] == 0);
  assert(perf_rotate_partition(all_on, 2, 1, grp) == 1);
  assert(grp[0] == PERF_ROTATE_ALWAYS_ON && grp[1] == PERF_ROTATE_ALWAYS_ON);
  assert(perf_rotate_partition(ev, 0, 0, grp) == 1);
  pass("partition_everything_fits_g1");
}

/* e0 always on, e1 + e2 group 0, e3 group 1, on CPUs 0 and 1. */
static struct perf_rotate *open_basic(struct perf_event_attr *attrs)
{
  static const int grp[4] = {PERF_ROTATE_ALWAYS_ON, 0, 0, 1};
  static const int cpus[2] = {0, 1};

  make_attrs(attrs, 4);
  return perf_rotate_open(attrs, grp, 4, 2, cpus, 2, &g_hooks);
}

/* Members open disabled under their leader with PERF_FORMAT_GROUP, always-on events open
 * enabled and ungrouped, group 0 is enabled on every CPU with one grouped ENABLE, and no fd is
 * read at open: every prev starts at the zero counts of a fresh event. A member that fails to
 * open keeps its errno sentinel. */
static void open_groups_disabled_and_seeded(void)
{
  struct perf_event_attr attrs[4];
  struct perf_rotate_sample out[4];
  struct perf_rotate *r;
  uint64_t v = 40;

  fake_perf_reset();
  fake_clock_set(0);
  fake_perf_fail_errno(0x102, 1, EACCES);
  r = open_basic(attrs);
  assert(r != NULL && perf_rotate_groups(r) == 2 && perf_rotate_active(r) == 0);
  for (int cpu = 0; cpu < 2; cpu++) {
    const struct fake_perf_call *ao = &g_fake_perf_calls[call_of(0, cpu)];
    const struct fake_perf_call *lead = &g_fake_perf_calls[call_of(1, cpu)];
    const struct fake_perf_call *g1 = &g_fake_perf_calls[call_of(3, cpu)];

    assert(ao->group_fd == -1 && !ao->disabled && ao->enabled);
    assert(!(ao->read_format & PERF_FORMAT_GROUP) && !ao->pinned && !ao->exclusive);
    assert(lead->group_fd == -1 && lead->disabled && lead->enabled);
    assert(lead->read_format ==
           (PERF_FORMAT_GROUP | PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING));
    assert(g1->group_fd == -1 && g1->disabled && !g1->enabled);
    assert(fake_perf_groups_enabled(cpu) == 1);
    assert(unread_bytes(call_of(1, cpu)) == 0);
  }
  assert(g_fake_perf_calls[call_of(2, 0)].group_fd == g_fake_perf_calls[call_of(1, 0)].rfd);
  assert(g_fake_perf_calls[call_of(2, 0)].disabled);
  assert(call_of(2, 1) == -1);
  /* Two ENABLEs, one per CPU, on the group 0 leaders, with PERF_IOC_FLAG_GROUP. */
  assert(g_fake_ioctl_n == 2);
  for (int i = 0; i < 2; i++) {
    assert(g_fake_ioctl_calls[i].request == PERF_EVENT_IOC_ENABLE);
    assert(g_fake_ioctl_calls[i].arg == PERF_IOC_FLAG_GROUP);
    assert(g_fake_ioctl_calls[i].fd == g_fake_perf_calls[call_of(1, i)].rfd);
  }

  /* CPU 1's group 0 has one opened member: the group read carries nr 1. */
  fake_clock_set(1000);
  fake_perf_push(call_of(0, 1), 500, 1000, 1000);
  push1(1, 1, v, 1000, 1000);
  perf_rotate_read_cpu(r, 2, out);
  for (int e = 0; e < 4; e++)
    assert(out[e].status == STATS_SENTINEL_READ_FAILED);
  perf_rotate_read_cpu(r, 1, out);
  assert(out[0].status == STATS_SENTINEL_OK && out[0].delta == 500.0);
  assert(out[1].status == STATS_SENTINEL_OK && out[1].delta == 40.0);
  assert(out[2].status == STATS_SENTINEL_PERMISSION_DENIED && out[2].delta == 0.0);
  perf_rotate_close(r);
  for (int i = 0; i < g_fake_perf_n; i++)
    assert(fake_perf_closed(i));
  pass("open_groups_disabled_and_seeded");
}

/* The first active read of a group publishes its real count (not a seed 0); a group's first
 * activation scales over the time since open. */
static void first_active_read_real_delta(void)
{
  struct perf_event_attr attrs[4];
  struct perf_rotate_sample out[4];
  struct perf_rotate *r;
  const uint64_t g0[2] = {300, 700};
  uint64_t g1 = 50;

  fake_perf_reset();
  fake_clock_set(0);
  r = open_basic(attrs);
  fake_clock_set(1000);
  fake_perf_push(call_of(0, 0), 9, 1000, 1000);
  fake_perf_push_group(call_of(1, 0), 2, 1000, 1000, g0);
  perf_rotate_read_cpu(r, 0, out);
  assert(out[1].status == STATS_SENTINEL_OK && out[1].delta == 300.0);
  assert(out[2].status == STATS_SENTINEL_OK && out[2].delta == 700.0);
  assert(out[1].times.enabled == 1000 && out[1].times.running == 1000);
  perf_rotate_step(r);

  /* Group 1 counted 1000 ns of the 2000 since open: its first value covers the whole span. */
  fake_clock_set(2000);
  fake_perf_push(call_of(0, 0), 19, 2000, 2000);
  push1(3, 0, g1, 1000, 1000);
  perf_rotate_read_cpu(r, 0, out);
  assert(out[3].status == STATS_SENTINEL_OK && out[3].delta == 100.0);
  assert(out[3].times.enabled == 1000);
  perf_rotate_close(r);
  pass("first_active_read_real_delta");
}

/* Members of a group that is not active are not read and publish ROTATED_OUT, delta 0, times
 * 0; their samples wait for the group's turn. */
static void rotated_out_not_read_publishes_rotated_out(void)
{
  struct perf_event_attr attrs[4];
  struct perf_rotate_sample out[4];
  struct perf_rotate *r;
  uint64_t g1 = 80;
  const uint64_t g0[2] = {1, 2};

  fake_perf_reset();
  fake_clock_set(0);
  r = open_basic(attrs);
  push1(3, 0, g1, 1000, 1000); /* already queued for group 1 */
  fake_clock_set(1000);
  fake_perf_push_group(call_of(1, 0), 2, 1000, 1000, g0);
  memset(out, 0x5a, sizeof(out));
  perf_rotate_read_cpu(r, 0, out);
  assert(out[3].status == STATS_SENTINEL_ROTATED_OUT && out[3].delta == 0.0);
  assert(out[3].times.enabled == 0 && out[3].times.running == 0);
  assert(unread_bytes(call_of(3, 0)) == 4 * (int)sizeof(uint64_t));
  /* Always-on events are read every collect (nothing queued here: READ_FAILED). */
  assert(out[0].status == STATS_SENTINEL_READ_FAILED);
  perf_rotate_step(r);
  fake_clock_set(2000);
  perf_rotate_read_cpu(r, 0, out);
  assert(out[3].status == STATS_SENTINEL_OK && out[3].delta == 160.0);
  assert(out[1].status == STATS_SENTINEL_ROTATED_OUT &&
         out[2].status == STATS_SENTINEL_ROTATED_OUT);
  assert(unread_bytes(call_of(3, 0)) == 0);
  perf_rotate_close(r);
  pass("rotated_out_not_read_publishes_rotated_out");
}

/* A fake PMU: each event counts at its own rate while its group is enabled, running a fixed
 * share of the enabled time. Collects are uneven (job edges, SIGHUP re-anchors); the sum of the
 * bridged deltas matches rate x time since open within 1%. */
static void wall_time_scaling_uneven_collects(void)
{
  static const uint64_t gaps[] = {30, 30, 7,  30, 600, 30, 13, 30, 30, 45, 2, 30, 30, 90,  30,
                                  1,  30, 30, 30, 300, 30, 17, 30, 30, 30, 5, 30, 30, 120, 30};
  static const double rate[3] = {3.0, 0.5, 11.0};
  static const int grp[3] = {0, 1, 2};
  static const int cpus[1] = {0};
  struct perf_event_attr attrs[3];
  struct perf_rotate_sample out[3];
  struct perf_rotate *r;
  uint64_t count[3] = {0, 0, 0}, en[3] = {0, 0, 0}, run[3] = {0, 0, 0};
  double sum[3] = {0, 0, 0};
  uint64_t last_read[3] = {0, 0, 0};
  uint64_t t = 0;

  fake_perf_reset();
  fake_clock_set(0);
  make_attrs(attrs, 3);
  r = perf_rotate_open(attrs, grp, 3, 3, cpus, 1, &g_hooks);
  assert(r != NULL);
  for (size_t k = 0; k < sizeof(gaps) / sizeof(gaps[0]); k++) {
    int a = perf_rotate_active(r);
    uint64_t d = gaps[k] * 1000000ULL;

    t += d;
    en[a] += d;
    run[a] += d * 9 / 10;
    count[a] += (uint64_t)(rate[a] * (double)(d * 9 / 10));
    fake_clock_set(t);
    push1((size_t)a, 0, count[a], en[a], run[a]);
    perf_rotate_read_cpu(r, 0, out);
    for (int e = 0; e < 3; e++) {
      if (e != a) {
        assert(out[e].status == STATS_SENTINEL_ROTATED_OUT);
        continue;
      }
      assert(out[e].status == STATS_SENTINEL_OK && out[e].delta >= 0.0);
      sum[e] += out[e].delta;
      last_read[e] = t;
    }
    perf_rotate_step(r);
  }
  for (int e = 0; e < 3; e++) {
    double truth = rate[e] * (double)last_read[e];

    assert(fabs(sum[e] - truth) <= 0.01 * truth);
  }
  perf_rotate_close(r);
  pass("wall_time_scaling_uneven_collects");
}

/* One global index: each step disables the active group and enables the next on every CPU
 * (grouped ioctls, DISABLE first), whatever was read; G = 1 and NULL never touch an ioctl. */
static void rotation_step_global_index(void)
{
  static const int grp3[3] = {0, 1, 2};
  static const int grp1[3] = {PERF_ROTATE_ALWAYS_ON, 0, 0};
  static const int cpus[2] = {0, 2};
  struct perf_event_attr attrs[3];
  struct perf_rotate *r;

  fake_perf_reset();
  fake_clock_set(0);
  make_attrs(attrs, 3);
  r = perf_rotate_open(attrs, grp3, 3, 3, cpus, 2, &g_hooks);
  assert(r != NULL);
  for (int s = 1; s <= 7; s++) {
    int n0 = g_fake_ioctl_n;
    int a = s % 3;
    int prev = (s + 2) % 3;

    perf_rotate_step(r);
    assert(perf_rotate_active(r) == a);
    assert(g_fake_ioctl_n == n0 + 4);
    for (int c = 0; c < 2; c++) {
      const struct fake_ioctl_call *off = &g_fake_ioctl_calls[n0 + 2 * c];
      const struct fake_ioctl_call *on = &g_fake_ioctl_calls[n0 + 2 * c + 1];

      assert(off->request == PERF_EVENT_IOC_DISABLE && off->arg == PERF_IOC_FLAG_GROUP);
      assert(off->fd == g_fake_perf_calls[call_of((size_t)prev, cpus[c])].rfd);
      assert(on->request == PERF_EVENT_IOC_ENABLE && on->arg == PERF_IOC_FLAG_GROUP);
      assert(on->fd == g_fake_perf_calls[call_of((size_t)a, cpus[c])].rfd);
      assert(fake_perf_groups_enabled(cpus[c]) == 1);
      assert(g_fake_perf_calls[call_of((size_t)a, cpus[c])].enabled);
    }
  }
  perf_rotate_close(r);

  fake_perf_reset();
  r = perf_rotate_open(attrs, grp1, 3, 1, cpus, 2, &g_hooks);
  assert(r != NULL && perf_rotate_groups(r) == 1);
  assert(g_fake_ioctl_n == 2);
  perf_rotate_step(r);
  perf_rotate_step(NULL);
  assert(g_fake_ioctl_n == 2 && perf_rotate_active(r) == 0);
  perf_rotate_close(r);
  pass("rotation_step_global_index");
}

/* A failed ENABLE on one CPU: that group's next read on that CPU is READ_FAILED without a read,
 * the other CPU reads normally, the index still advances, and the next steps recover. The
 * perf_ioctl_enable fault point does the same. */
static void ioctl_enable_fail_read_failed_next_read(void)
{
  static const int grp[2] = {0, 1};
  static const int cpus[2] = {0, 1};
  struct perf_event_attr attrs[2];
  struct perf_rotate_sample out[2];
  struct perf_rotate *r;
  uint64_t v = 10;

  fake_perf_reset();
  fake_clock_set(0);
  make_attrs(attrs, 2);
  r = perf_rotate_open(attrs, grp, 2, 2, cpus, 2, &g_hooks);
  fake_perf_ioctl_fail(g_fake_perf_calls[call_of(1, 1)].rfd, PERF_EVENT_IOC_ENABLE, EIO);
  perf_rotate_step(r);
  assert(perf_rotate_active(r) == 1);
  assert(fake_perf_groups_enabled(0) == 1 && fake_perf_groups_enabled(1) == 0);
  fake_perf_ioctl_fail(-1, 0, 0);
  fake_clock_set(1000);
  push1(1, 0, v, 1000, 1000);
  push1(1, 1, v, 1000, 1000);
  perf_rotate_read_cpu(r, 1, out);
  assert(out[1].status == STATS_SENTINEL_READ_FAILED && out[1].delta == 0.0);
  assert(out[0].status == STATS_SENTINEL_ROTATED_OUT);
  assert(unread_bytes(call_of(1, 1)) > 0); /* not read */
  perf_rotate_read_cpu(r, 0, out);
  assert(out[1].status == STATS_SENTINEL_OK);
  perf_rotate_step(r); /* CPU 1 has nothing enabled: only the ENABLE of group 0 */
  assert(perf_rotate_active(r) == 0);
  assert(fake_perf_groups_enabled(0) == 1 && fake_perf_groups_enabled(1) == 1);
  perf_rotate_step(r);
  assert(g_fake_perf_calls[call_of(1, 1)].enabled);
  /* The queued sample now spans the gap: 10 counts in 1000 ns enabled over 2000 ns since open. */
  fake_clock_set(2000);
  perf_rotate_read_cpu(r, 1, out);
  assert(out[1].status == STATS_SENTINEL_OK && out[1].delta == 20.0);

  /* The fault point: same latch, then the index keeps moving. */
  g_forced_point = "perf_ioctl_enable";
  perf_rotate_step(r);
  g_forced_point = NULL;
  assert(perf_rotate_active(r) == 0);
  perf_rotate_read_cpu(r, 0, out);
  assert(out[0].status == STATS_SENTINEL_READ_FAILED);
  perf_rotate_close(r);
  pass("ioctl_enable_fail_read_failed_next_read");
}

/* A failed DISABLE: the CPU skips the ENABLE (never two groups on), the group that should run
 * reads READ_FAILED, the stuck group stays recorded and both ioctls retry next step; when the
 * stuck group is the next one nothing is done and it reads normally. */
static void ioctl_disable_fail_never_two_groups(void)
{
  static const int grp3[3] = {0, 1, 2};
  static const int grp2[2] = {0, 1};
  static const int cpus[1] = {0};
  struct perf_event_attr attrs[3];
  struct perf_rotate_sample out[3];
  struct perf_rotate *r;
  uint64_t v = 7;

  fake_perf_reset();
  fake_clock_set(0);
  make_attrs(attrs, 3);
  r = perf_rotate_open(attrs, grp3, 3, 3, cpus, 1, &g_hooks);
  fake_perf_ioctl_fail(g_fake_perf_calls[call_of(0, 0)].rfd, PERF_EVENT_IOC_DISABLE, EIO);
  perf_rotate_step(r);
  assert(perf_rotate_active(r) == 1);
  assert(fake_perf_groups_enabled(0) == 1 && g_fake_perf_calls[call_of(0, 0)].enabled);
  assert(g_fake_ioctl_calls[g_fake_ioctl_n - 1].request == PERF_EVENT_IOC_DISABLE);
  push1(1, 0, v, 0, 0);
  perf_rotate_read_cpu(r, 0, out);
  assert(out[1].status == STATS_SENTINEL_READ_FAILED);
  assert(out[0].status == STATS_SENTINEL_ROTATED_OUT);
  fake_perf_ioctl_fail(-1, 0, 0);
  perf_rotate_step(r); /* retry: DISABLE group 0, ENABLE group 2 */
  assert(perf_rotate_active(r) == 2);
  assert(fake_perf_groups_enabled(0) == 1 && g_fake_perf_calls[call_of(2, 0)].enabled);
  assert(!g_fake_perf_calls[call_of(0, 0)].enabled);
  perf_rotate_close(r);

  /* G = 2: the stuck group is the next one, so the step leaves it enabled. */
  fake_perf_reset();
  fake_clock_set(0);
  r = perf_rotate_open(attrs, grp2, 2, 2, cpus, 1, &g_hooks);
  g_forced_point = "perf_ioctl_disable";
  perf_rotate_step(r);
  g_forced_point = NULL;
  assert(perf_rotate_active(r) == 1 && fake_perf_groups_enabled(0) == 1);
  {
    int n0 = g_fake_ioctl_n;

    perf_rotate_step(r);
    assert(perf_rotate_active(r) == 0 && g_fake_ioctl_n == n0);
  }
  /* Group 0 counted the whole 2000 ns: its read needs no extra wall scaling. */
  fake_clock_set(2000);
  push1(0, 0, 400, 2000, 2000);
  perf_rotate_read_cpu(r, 0, out);
  assert(out[0].status == STATS_SENTINEL_OK && out[0].delta == 400.0);
  perf_rotate_close(r);
  pass("ioctl_disable_fail_never_two_groups");
}

/* Reopen (holder budget re-plan) closes every fd, opens the new plan disabled, enables group 0
 * at index 0 and seeds at zero; an invalid plan is refused and keeps the current one. */
static void reopen_restarts_index_and_reseeds(void)
{
  static const int grp_a[4] = {PERF_ROTATE_ALWAYS_ON, 0, 0, 1};
  static const int grp_b[4] = {PERF_ROTATE_ALWAYS_ON, 0, 1, 2};
  static const int bad[4] = {0, 1, 2, 5};
  static const int cpus[1] = {0};
  struct perf_event_attr attrs[4];
  struct perf_rotate_sample out[4];
  struct perf_rotate *r;
  int first_new;
  uint64_t v = 33;

  fake_perf_reset();
  fake_clock_set(0);
  make_attrs(attrs, 4);
  r = perf_rotate_open(attrs, grp_a, 4, 2, cpus, 1, &g_hooks);
  perf_rotate_set_core(r);
  perf_rotate_step(r);
  assert(perf_rotate_active(r) == 1);
  assert(perf_rotate_reopen(r, bad, 3) == -1);
  assert(perf_rotate_reopen(r, grp_b, 0) == -1);
  assert(perf_rotate_groups(r) == 2 && perf_rotate_active(r) == 1);

  first_new = g_fake_perf_n;
  fake_clock_set(5000);
  assert(perf_rotate_reopen(r, grp_b, 3) == 0);
  for (int i = 0; i < first_new; i++)
    assert(fake_perf_closed(i));
  assert(g_fake_perf_n == first_new + 4);
  assert(perf_rotate_groups(r) == 3 && perf_rotate_active(r) == 0);
  assert(perf_rotate_core() == r);
  for (int i = first_new + 1; i < g_fake_perf_n; i++)
    assert(g_fake_perf_calls[i].disabled && g_fake_perf_calls[i].group_fd == -1);
  assert(g_fake_perf_calls[first_new + 1].enabled && fake_perf_groups_enabled(0) == 1);
  /* Seeded at zero; the wall factor counts from the reopen, not the first open. */
  fake_clock_set(6000);
  fake_perf_push_group(first_new + 1, 1, 1000, 1000, &v);
  perf_rotate_read_cpu(r, 0, out);
  assert(out[1].status == STATS_SENTINEL_OK && out[1].delta == 33.0);
  assert(out[2].status == STATS_SENTINEL_ROTATED_OUT &&
         out[3].status == STATS_SENTINEL_ROTATED_OUT);
  perf_rotate_close(r);
  assert(perf_rotate_core() == NULL);
  pass("reopen_restarts_index_and_reseeds");
}

/* A reader's software lifetime (life += delta + 0.5 when the delta is > 0, published modulo
 * 2^48) fed by rotated reads around the 2^48 boundary: it never goes back, and each published
 * step forward (mod 2^48) is the delta added. */
static void life_monotone_across_w48_wrap(void)
{
  static const int grp[2] = {0, 1};
  static const int cpus[1] = {0};
  struct perf_event_attr attrs[2];
  struct perf_rotate_sample out[2];
  struct perf_rotate *r;
  uint64_t life = W48 - 5000;
  uint64_t published = life % W48;
  uint64_t raw = 0, en = 0, t = 0;
  int wrapped = 0;

  fake_perf_reset();
  fake_clock_set(0);
  make_attrs(attrs, 2);
  r = perf_rotate_open(attrs, grp, 2, 2, cpus, 1, &g_hooks);
  for (int k = 0; k < 12; k++) {
    int a = perf_rotate_active(r);

    t += 1000;
    fake_clock_set(t);
    if (a == 0) {
      en += 1000;
      raw += 700;
      push1(0, 0, raw, en, en);
    }
    perf_rotate_read_cpu(r, 0, out);
    if (out[0].status == STATS_SENTINEL_OK && out[0].delta > 0.0) {
      uint64_t step = (uint64_t)(out[0].delta + 0.5);
      uint64_t next;

      /* Active collects after the first span two collects of wall time: 700 x 2. */
      assert(step == (k == 0 ? 700 : 1400));
      life += step;
      next = life % W48;
      assert(((next - published) & (W48 - 1)) == step);
      wrapped |= next < published;
      published = next;
    } else {
      assert(out[0].status == STATS_SENTINEL_ROTATED_OUT && out[0].delta == 0.0);
    }
    perf_rotate_step(r);
  }
  assert(wrapped);
  assert(life > W48);
  perf_rotate_close(r);
  pass("life_monotone_across_w48_wrap");
}

/* NULL and invalid arguments: no rotator, G 1, index 0, no crash. */
static void core_registration_and_invalid_args(void)
{
  static const int grp[1] = {0};
  static const int too_big_g[1] = {1};
  static const int cpus[1] = {0};
  int many[PERF_ROTATE_MAX_MEMBERS + 1];
  struct perf_event_attr attrs[PERF_ROTATE_MAX_MEMBERS + 1];
  struct perf_rotate_sample out[1];

  fake_perf_reset();
  make_attrs(attrs, PERF_ROTATE_MAX_MEMBERS + 1);
  for (int i = 0; i <= PERF_ROTATE_MAX_MEMBERS; i++)
    many[i] = 0;
  assert(perf_rotate_open(NULL, grp, 1, 1, cpus, 1, &g_hooks) == NULL);
  assert(perf_rotate_open(attrs, NULL, 1, 1, cpus, 1, &g_hooks) == NULL);
  assert(perf_rotate_open(attrs, grp, 1, 1, NULL, 1, &g_hooks) == NULL);
  assert(perf_rotate_open(attrs, grp, 0, 1, cpus, 1, &g_hooks) == NULL);
  assert(perf_rotate_open(attrs, grp, 1, 0, cpus, 1, &g_hooks) == NULL);
  assert(perf_rotate_open(attrs, grp, 1, 1, cpus, 0, &g_hooks) == NULL);
  assert(perf_rotate_open(attrs, too_big_g, 1, 1, cpus, 1, &g_hooks) == NULL);
  assert(perf_rotate_open(attrs, many, PERF_ROTATE_MAX_MEMBERS + 1, 1, cpus, 1, &g_hooks) == NULL);
  assert(g_fake_perf_n == 0);
  assert(perf_rotate_groups(NULL) == 1 && perf_rotate_active(NULL) == 0);
  assert(perf_rotate_reopen(NULL, grp, 1) == -1);
  perf_rotate_read_cpu(NULL, 0, out);
  perf_rotate_close(NULL);
  perf_rotate_set_core(NULL);
  assert(perf_rotate_core() == NULL);
  pass("core_registration_and_invalid_args");
}

int main(void)
{
  partition_ffd_intel_reduced_wd_on();
  partition_ffd_intel_reduced_wd_off();
  partition_composite_cogrouped();
  partition_composite_split_when_too_big();
  partition_zen5_wd_on();
  partition_everything_fits_g1();
  open_groups_disabled_and_seeded();
  first_active_read_real_delta();
  rotated_out_not_read_publishes_rotated_out();
  wall_time_scaling_uneven_collects();
  rotation_step_global_index();
  ioctl_enable_fail_read_failed_next_read();
  ioctl_disable_fail_never_two_groups();
  reopen_restarts_index_and_reseeds();
  life_monotone_across_w48_wrap();
  core_registration_and_invalid_args();
  fake_perf_reset();
  return 0;
}

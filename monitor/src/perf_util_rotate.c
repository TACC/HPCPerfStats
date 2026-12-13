/* Self-rotation of perf event sets that do not fit the PMU counters (see perf_util_rotate.h). */
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include "monitor_log.h"
#include "perf_util_rotate.h"
#include "stats_sentinel_debug.h"

#ifndef PERF_FLAG_FD_CLOEXEC
#define PERF_FLAG_FD_CLOEXEC (1UL << 3)
#endif

#define ROTATE_SCALED_FORMAT (PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING)
#define ROTATE_GROUP_FORMAT (ROTATE_SCALED_FORMAT | PERF_FORMAT_GROUP)
/* PERF_FORMAT_GROUP read: {nr, time_enabled, time_running, value[nr]}. */
#define ROTATE_GROUP_HDR 3

struct perf_rotate {
  size_t n; /* events */
  int g;    /* groups */
  int n_cpus;
  struct perf_event_attr *attrs;
  int *group_of;
  int *cpus;
  struct perf_rotate_hooks hooks;
  int active;
  /* Per CPU and event, [cpu * n + event]: fd (-1 when the open failed), its open sentinel. */
  int *fd;
  unsigned char *open_code;
  struct perf_prev *prev;
  /* Per CPU and group, [cpu * g + group]: leader fd (-1: no member opened), opened members,
   * time of the group's previous active read (open time before its first), and a READ_FAILED
   * latched by a failed ioctl for the group's next read. */
  int *leader;
  int *nr;
  uint64_t *last_active;
  unsigned char *latched;
  /* Per CPU: the group enabled on it (-1: none), and whether an ioctl failure was logged. */
  int *enabled;
  unsigned char *warned;
  uint64_t buf[ROTATE_GROUP_HDR + PERF_ROTATE_MAX_MEMBERS];
};

/* The core reader's rotator (perf_rotate_set_core). */
static struct perf_rotate *g_core;

int perf_group_open_cpu(const struct perf_event_attr *attr, int cpu, int group_fd)
{
  if (attr == NULL || cpu < 0) {
    errno = EINVAL;
    return -1;
  }
  return (int)syscall(__NR_perf_event_open, attr, (pid_t)-1, cpu, group_fd, PERF_FLAG_FD_CLOEXEC);
}

int perf_ioctl_cpu(int fd, unsigned long request, unsigned long arg)
{
  return ioctl(fd, request, arg);
}

static uint64_t rotate_now(const struct perf_rotate *r)
{
  struct timespec ts;

  if (r->hooks.now_ns != NULL)
    return r->hooks.now_ns();
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
    return 0;
  return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

/* 0 when every event is always on or in a group 0..g-1 of at most PERF_ROTATE_MAX_MEMBERS. */
static int rotate_plan_valid(const int *group_of, size_t n, int g)
{
  if (group_of == NULL || g < 1)
    return -1;
  for (size_t e = 0; e < n; e++)
    if (group_of[e] != PERF_ROTATE_ALWAYS_ON && (group_of[e] < 0 || group_of[e] >= g))
      return -1;
  for (int k = 0; k < g; k++) {
    int members = 0;

    for (size_t e = 0; e < n; e++)
      members += group_of[e] == k;
    if (members > PERF_ROTATE_MAX_MEMBERS)
      return -1;
  }
  return 0;
}

struct rotate_group_state {
  int *leader;
  int *nr;
  uint64_t *last_active;
  unsigned char *latched;
};

static void rotate_group_state_free(struct rotate_group_state *s)
{
  free(s->leader);
  free(s->nr);
  free(s->last_active);
  free(s->latched);
}

static int rotate_group_state_alloc(struct rotate_group_state *s, int n_cpus, int g)
{
  size_t k = (size_t)n_cpus * (size_t)g;

  s->leader = calloc(k, sizeof(*s->leader));
  s->nr = calloc(k, sizeof(*s->nr));
  s->last_active = calloc(k, sizeof(*s->last_active));
  s->latched = calloc(k, sizeof(*s->latched));
  if (s->leader == NULL || s->nr == NULL || s->last_active == NULL || s->latched == NULL) {
    rotate_group_state_free(s);
    return -1;
  }
  return 0;
}

/* Replaces the rotator's per-group state (freeing the old one) with @p s for @p g groups. */
static void rotate_group_state_install(struct perf_rotate *r, struct rotate_group_state *s, int g)
{
  struct rotate_group_state old = {r->leader, r->nr, r->last_active, r->latched};

  rotate_group_state_free(&old);
  r->leader = s->leader;
  r->nr = s->nr;
  r->last_active = s->last_active;
  r->latched = s->latched;
  r->g = g;
}

static void rotate_close_fds(struct perf_rotate *r)
{
  size_t k;

  for (k = 0; k < r->n * (size_t)r->n_cpus; k++) {
    if (r->fd[k] >= 0)
      close(r->fd[k]);
    r->fd[k] = -1;
  }
}

/* Opens every event on CPU slot @p c: always-on events ungrouped and enabled, group members
 * disabled under the first member of their group that opens. Every prev starts at the zero
 * counts of a fresh event. */
static void rotate_open_cpu(struct perf_rotate *r, int c)
{
  for (size_t e = 0; e < r->n; e++) {
    size_t k = (size_t)c * r->n + e;
    struct perf_event_attr a = r->attrs[e];
    int grp = r->group_of[e];
    int *leader = grp >= 0 ? &r->leader[c * r->g + grp] : NULL;

    a.disabled = leader != NULL;
    a.read_format = leader != NULL ? ROTATE_GROUP_FORMAT : ROTATE_SCALED_FORMAT;
    r->fd[k] = r->hooks.open(&a, r->cpus[c], leader != NULL ? *leader : -1);
    memset(&r->prev[k], 0, sizeof(r->prev[k]));
    r->prev[k].seeded = 1;
    if (r->fd[k] < 0) {
      r->open_code[k] = (unsigned char)perf_open_sentinel(errno);
      continue;
    }
    r->open_code[k] = STATS_SENTINEL_OK;
    if (leader != NULL) {
      if (*leader < 0)
        *leader = r->fd[k];
      r->nr[c * r->g + grp]++;
    }
  }
}

static void rotate_warn_once(struct perf_rotate *r, int c, const char *op, int grp, int err)
{
  if (r->warned[c])
    return;
  r->warned[c] = 1;
  monitor_log_warn("perf_util_rotate: cpu %d: %s of perf group %d failed (%s); its next read is "
                   "READ_FAILED, later failures on this cpu are not logged\n",
                   r->cpus[c], op, grp, strerror(err));
}

/* PERF_EVENT_IOC_{ENABLE,DISABLE} with PERF_IOC_FLAG_GROUP on CPU slot @p c's leader of @p grp;
 * 0, or -1 after latching READ_FAILED for @p latch_grp and logging once. */
static int rotate_ioctl(struct perf_rotate *r, int c, int grp, int enable, int latch_grp)
{
  int fd = r->leader[c * r->g + grp];
  int rc;

  if (enable)
    rc = STATS_FAULT("perf_ioctl_enable", NULL, &errno)
             ? -1
             : r->hooks.ioctl(fd, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP);
  else
    rc = STATS_FAULT("perf_ioctl_disable", NULL, &errno)
             ? -1
             : r->hooks.ioctl(fd, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP);
  if (rc == 0)
    return 0;
  r->latched[c * r->g + latch_grp] = 1;
  rotate_warn_once(r, c, enable ? "enable" : "disable", grp, errno);
  return -1;
}

/* Opens the plan on every CPU, enables group 0 and restarts at index 0. */
static void rotate_start(struct perf_rotate *r)
{
  uint64_t now;

  for (int k = 0; k < r->n_cpus * r->g; k++)
    r->leader[k] = -1;
  for (int c = 0; c < r->n_cpus; c++)
    rotate_open_cpu(r, c);
  now = rotate_now(r);
  for (int k = 0; k < r->n_cpus * r->g; k++)
    r->last_active[k] = now;
  r->active = 0;
  for (int c = 0; c < r->n_cpus; c++) {
    r->enabled[c] = -1;
    if (r->leader[c * r->g] >= 0 && rotate_ioctl(r, c, 0, 1, 0) == 0)
      r->enabled[c] = 0;
  }
}

static void *rotate_dup(const void *src, size_t n, size_t size)
{
  void *p = malloc(n * size);

  if (p != NULL)
    memcpy(p, src, n * size);
  return p;
}

struct perf_rotate *perf_rotate_open(const struct perf_event_attr *attrs, const int *group_of,
                                     size_t n_events, int n_groups, const int *cpus, int n_cpus,
                                     const struct perf_rotate_hooks *hooks)
{
  struct perf_rotate *r;
  struct rotate_group_state s;
  size_t k;

  if (attrs == NULL || cpus == NULL || n_events == 0 || n_cpus < 1 ||
      rotate_plan_valid(group_of, n_events, n_groups) != 0)
    return NULL;
  r = calloc(1, sizeof(*r));
  if (r == NULL)
    return NULL;
  k = n_events * (size_t)n_cpus;
  r->n = n_events;
  r->g = n_groups;
  r->n_cpus = n_cpus;
  if (hooks != NULL)
    r->hooks = *hooks;
  if (r->hooks.open == NULL)
    r->hooks.open = perf_group_open_cpu;
  if (r->hooks.ioctl == NULL)
    r->hooks.ioctl = perf_ioctl_cpu;
  r->attrs = rotate_dup(attrs, n_events, sizeof(*attrs));
  r->group_of = rotate_dup(group_of, n_events, sizeof(*group_of));
  r->cpus = rotate_dup(cpus, (size_t)n_cpus, sizeof(*cpus));
  r->fd = malloc(k * sizeof(*r->fd));
  for (size_t i = 0; r->fd != NULL && i < k; i++)
    r->fd[i] = -1;
  r->open_code = calloc(k, sizeof(*r->open_code));
  r->prev = calloc(k, sizeof(*r->prev));
  r->enabled = calloc((size_t)n_cpus, sizeof(*r->enabled));
  r->warned = calloc((size_t)n_cpus, sizeof(*r->warned));
  if (r->attrs == NULL || r->group_of == NULL || r->cpus == NULL || r->fd == NULL ||
      r->open_code == NULL || r->prev == NULL || r->enabled == NULL || r->warned == NULL ||
      rotate_group_state_alloc(&s, n_cpus, n_groups) != 0) {
    perf_rotate_close(r);
    return NULL;
  }
  rotate_group_state_install(r, &s, n_groups);
  rotate_start(r);
  return r;
}

int perf_rotate_reopen(struct perf_rotate *r, const int *group_of, int n_groups)
{
  struct rotate_group_state s;

  if (r == NULL || rotate_plan_valid(group_of, r->n, n_groups) != 0 ||
      rotate_group_state_alloc(&s, r->n_cpus, n_groups) != 0)
    return -1;
  rotate_close_fds(r);
  rotate_group_state_install(r, &s, n_groups);
  memcpy(r->group_of, group_of, r->n * sizeof(*group_of));
  rotate_start(r);
  return 0;
}

void perf_rotate_close(struct perf_rotate *r)
{
  if (r == NULL)
    return;
  if (g_core == r)
    g_core = NULL;
  if (r->fd != NULL)
    rotate_close_fds(r);
  free(r->attrs);
  free(r->group_of);
  free(r->cpus);
  free(r->fd);
  free(r->open_code);
  free(r->prev);
  free(r->leader);
  free(r->nr);
  free(r->last_active);
  free(r->latched);
  free(r->enabled);
  free(r->warned);
  free(r);
}

int perf_rotate_groups(const struct perf_rotate *r)
{
  return r != NULL ? r->g : 1;
}

int perf_rotate_active(const struct perf_rotate *r)
{
  return r != NULL ? r->active : 0;
}

static void rotate_mark(struct perf_rotate_sample *out, enum stats_sentinel status)
{
  out->delta = 0.0;
  out->status = status;
  out->times.enabled = out->times.running = 0;
}

/* The active group on CPU slot @p c: one read of {nr, enabled, running, values}; each member
 * scaled by enabled / running and, when groups rotate, by the wall time since the group's
 * previous active read over its enabled time this collect. */
static void rotate_read_group(struct perf_rotate *r, int c, struct perf_rotate_sample *out)
{
  int grp = r->active;
  int gk = c * r->g + grp;
  size_t want = (size_t)(ROTATE_GROUP_HDR + r->nr[gk]) * sizeof(r->buf[0]);
  int ok = 0;
  int measured = 0;
  uint64_t now;
  int i = 0;

  if (r->leader[gk] < 0)
    return;
  /* A failed ENABLE (or a DISABLE of the previous group that failed and so skipped it) latched
   * READ_FAILED: the group did not count this collect, so no read. */
  if (r->latched[gk])
    r->latched[gk] = 0;
  else
    ok = read(r->leader[gk], r->buf, want) == (ssize_t)want && r->buf[0] == (uint64_t)r->nr[gk];
  now = r->g > 1 ? rotate_now(r) : 0; /* the wall factor applies only when groups rotate */
  for (size_t e = 0; e < r->n; e++) {
    size_t k = (size_t)c * r->n + e;
    uint64_t sample[3];
    struct perf_rotate_sample *o = &out[e];

    if (r->group_of[e] != grp || r->fd[k] < 0)
      continue;
    if (!ok) {
      rotate_mark(o, STATS_SENTINEL_READ_FAILED);
      continue;
    }
    sample[0] = r->buf[ROTATE_GROUP_HDR + i++];
    sample[1] = r->buf[1];
    sample[2] = r->buf[2];
    o->status = perf_scale_sample(&r->prev[k], sample, &o->delta, &o->times);
    if (o->status == STATS_SENTINEL_OK && o->times.enabled == 0) {
      /* The group was never enabled since its previous read: nothing measured. */
      rotate_mark(o, STATS_SENTINEL_READ_FAILED);
      continue;
    }
    if (o->status == STATS_SENTINEL_OK && r->g > 1)
      o->delta *= (double)(now - r->last_active[gk]) / (double)o->times.enabled;
    measured = 1;
  }
  if (measured)
    r->last_active[gk] = now;
}

void perf_rotate_read_cpu(struct perf_rotate *r, int cpu_slot, struct perf_rotate_sample *out)
{
  if (r == NULL || out == NULL)
    return;
  if (cpu_slot < 0 || cpu_slot >= r->n_cpus) {
    for (size_t e = 0; e < r->n; e++)
      rotate_mark(&out[e], STATS_SENTINEL_READ_FAILED);
    return;
  }
  for (size_t e = 0; e < r->n; e++) {
    size_t k = (size_t)cpu_slot * r->n + e;
    struct perf_rotate_sample *o = &out[e];

    if (r->fd[k] < 0)
      rotate_mark(o, (enum stats_sentinel)r->open_code[k]);
    else if (r->group_of[e] == PERF_ROTATE_ALWAYS_ON)
      perf_read_scaled(r->fd[k], &r->prev[k], &o->delta, &o->times, &o->status);
    else if (r->group_of[e] != r->active)
      rotate_mark(o, STATS_SENTINEL_ROTATED_OUT);
  }
  /* Fills every opened member of the active group. */
  rotate_read_group(r, cpu_slot, out);
}

void perf_rotate_step(struct perf_rotate *r)
{
  int next;

  if (r == NULL || r->g <= 1)
    return;
  next = (r->active + 1) % r->g;
  for (int c = 0; c < r->n_cpus; c++) {
    int cur = r->enabled[c];

    /* The active group's collect is over: a latch nobody read must not reach its next turn. */
    r->latched[c * r->g + r->active] = 0;
    if (cur == next)
      continue;
    /* Never two groups enabled: a failed DISABLE skips the ENABLE and retries next step. */
    if (cur >= 0 && rotate_ioctl(r, c, cur, 0, next) != 0)
      continue;
    r->enabled[c] = -1;
    if (r->leader[c * r->g + next] >= 0 && rotate_ioctl(r, c, next, 1, next) == 0)
      r->enabled[c] = next;
  }
  r->active = next;
}

void perf_rotate_set_core(struct perf_rotate *r)
{
  g_core = r;
}

struct perf_rotate *perf_rotate_core(void)
{
  return g_core;
}

/* One rotated event, or a composite whose members fit one group together. */
struct rotate_item {
  unsigned int slots;
  int members;
  size_t first; /* lowest event index: the tie-break, and the item's id */
  int group;
};

static int rotate_item_cmp(const void *a, const void *b)
{
  const struct rotate_item *x = a;
  const struct rotate_item *y = b;

  if (x->slots != y->slots)
    return x->slots > y->slots ? -1 : 1;
  return x->first < y->first ? -1 : 1;
}

/* Slots and member count of the rotated members of composite @p id. */
static unsigned int rotate_bundle(const struct perf_rotate_event *ev, size_t n, int id,
                                  int *members)
{
  unsigned int slots = 0;

  *members = 0;
  for (size_t j = 0; j < n; j++)
    if (!ev[j].always_on && ev[j].composite == id) {
      slots += ev[j].slots;
      ++*members;
    }
  return slots;
}

/* Items of the rotated events into @p items; @p item_first[e] gets the first event of e's item.
 * @return the item count. */
static size_t rotate_items(const struct perf_rotate_event *ev, size_t n, long capacity,
                           struct rotate_item *items, size_t *item_first)
{
  size_t n_items = 0;

  for (size_t e = 0; e < n; e++) {
    int members = 1;
    unsigned int slots = ev[e].slots;
    int bundled = 0;

    if (ev[e].always_on)
      continue;
    if (ev[e].composite > 0) {
      unsigned int b = rotate_bundle(ev, n, ev[e].composite, &members);

      bundled = members > 1 && (long)b <= capacity && members <= PERF_ROTATE_MAX_MEMBERS;
      if (bundled)
        slots = b;
      else
        members = 1;
    }
    item_first[e] = e;
    for (size_t j = 0; bundled && j < e; j++)
      if (!ev[j].always_on && ev[j].composite == ev[e].composite) {
        item_first[e] = j; /* a later member of a bundle already placed */
        break;
      }
    if (item_first[e] != e)
      continue;
    items[n_items].slots = slots;
    items[n_items].members = members;
    items[n_items].first = e;
    n_items++;
  }
  return n_items;
}

/* First-fit decreasing of the sorted @p items into groups of @p capacity slots (@p room and
 * @p count are scratch of n_items entries); returns G. */
static int rotate_ffd(struct rotate_item *items, size_t n_items, long capacity, long *room,
                      int *count)
{
  int g = 0;

  for (size_t i = 0; i < n_items; i++) {
    int k = 0;

    while (k < g && (room[k] < (long)items[i].slots ||
                     count[k] + items[i].members > PERF_ROTATE_MAX_MEMBERS))
      k++;
    if (k == g) {
      room[g] = capacity;
      count[g++] = 0;
    }
    room[k] -= (long)items[i].slots;
    count[k] += items[i].members;
    items[i].group = k;
  }
  return g;
}

int perf_rotate_partition(const struct perf_rotate_event *ev, size_t n, unsigned int free_counters,
                          int *group_out)
{
  long capacity = (long)free_counters;
  struct rotate_item *items;
  size_t *item_first;
  long *room;
  int *count;
  size_t n_items;
  int g = -1;

  if (ev == NULL || group_out == NULL)
    return -1;
  for (size_t e = 0; e < n; e++)
    if (ev[e].always_on)
      capacity -= (long)ev[e].slots;
  /* Begin-time scratch (never in collect), n + 1 so n == 0 still allocates. */
  items = malloc((n + 1) * sizeof(*items));
  item_first = malloc((n + 1) * sizeof(*item_first));
  room = malloc((n + 1) * sizeof(*room));
  count = malloc((n + 1) * sizeof(*count));
  if (items == NULL || item_first == NULL || room == NULL || count == NULL)
    goto out;
  n_items = rotate_items(ev, n, capacity, items, item_first);
  for (size_t i = 0; i < n_items; i++)
    if (capacity < 1 || (long)items[i].slots > capacity)
      goto out;
  qsort(items, n_items, sizeof(*items), rotate_item_cmp);
  g = n_items > 0 ? rotate_ffd(items, n_items, capacity, room, count) : 1;
  for (size_t e = 0; e < n; e++) {
    group_out[e] = PERF_ROTATE_ALWAYS_ON;
    for (size_t i = 0; !ev[e].always_on && i < n_items; i++)
      if (items[i].first == item_first[e])
        group_out[e] = items[i].group;
  }
out:
  free(items);
  free(item_first);
  free(room);
  free(count);
  return g;
}

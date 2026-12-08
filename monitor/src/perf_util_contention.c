/* Runtime PMU contention verdict (see perf_util_contention.h). Portable C; no syscalls on the
 * quiet path (the clock is read only while a machine is on and the collect is uncontended, or
 * when the node state changes). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "monitor_log.h"
#include "monitor_release_log.h"
#include "perf_util_contention.h"
#include "perf_util_holders.h"

#define NS_PER_S 1000000000.0

/* One window / threshold / hold machine. */
struct machine {
  unsigned int below_run; /* consecutive contended collects while off */
  long long above_since;  /* ns of the first uncontended collect while on; -1 = none */
  unsigned char on;
};

struct cpu_state {
  struct machine warn;
  struct machine gate;
  double ratio_gp;        /* general-slot ratio of the last measured collect */
  unsigned char seeded;   /* a measured collect was seen since begin */
  unsigned char measured; /* measured in the collect being fed (cleared by node update) */
};

struct pmu_contention {
  struct pmu_contention_cfg cfg;
  char mode_note[256];
  struct cpu_state *cpus;
  int ncpus;
  int was_contended; /* node had a contended CPU after the previous collect */
  int node_seeded;   /* node saw a measured collect since begin */
};

/* Log limit and episode state: outside the per-reader object, so a SIGHUP re-begin keeps them. */
static struct {
  long long last_warn;
  long long last_info;
  int have_warn;
  int have_info;
  int episode_logged; /* the current episode's WARN was logged */
} g_rate;

static long long monotonic_ns(void)
{
  struct timespec ts;

  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
    return 0;
  return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

void pmu_contention_mode_note(enum cpu_counter_mode eff, enum cpu_counter_mode requested,
                              const struct perf_mux *m, char *buf, size_t cap)
{
  if (buf == NULL || cap == 0)
    return;
  if (eff == CPU_COUNTER_MODE_REDUCED)
    snprintf(buf, cap,
             "cpu_counter_mode reduced: FLOP keys publish PMU_CONTENDED on contended CPUs");
  else if (requested == CPU_COUNTER_MODE_AUTO && m != NULL)
    snprintf(buf, cap,
             "cpu_counter_mode auto is full because perf_event_mux_interval_ms is %ld ms, above "
             "the kernel default %ld ms; counters left as they are",
             m->interval_ms, m->default_ms);
  else
    snprintf(buf, cap, "cpu_counter_mode full: counters left as they are");
}

struct pmu_contention *pmu_contention_new(int ncpus, const struct pmu_contention_cfg *cfg)
{
  struct pmu_contention *pc;
  int i;

  if (ncpus <= 0 || (pc = (struct pmu_contention *)calloc(1, sizeof(*pc))) == NULL)
    return NULL;
  if (cfg != NULL)
    pc->cfg = *cfg;
  if (pc->cfg.window <= 0 || pc->cfg.window > PMU_CONTENTION_WINDOW_MAX)
    pc->cfg.window = PMU_CONTENTION_WINDOW_DEFAULT;
  if (!(pc->cfg.threshold > 0.0 && pc->cfg.threshold <= 1.0))
    pc->cfg.threshold = PMU_CONTENTION_THRESHOLD_DEFAULT;
  if (!(pc->cfg.hold_s > 0.0))
    pc->cfg.hold_s = PMU_CONTENTION_HOLD_DEFAULT_S;
  if (pc->cfg.clock_ns == NULL)
    pc->cfg.clock_ns = monotonic_ns;
  snprintf(pc->mode_note, sizeof(pc->mode_note), "%s",
           pc->cfg.mode_note != NULL ? pc->cfg.mode_note : "");
  pc->cfg.mode_note = pc->mode_note;
  pc->cpus = (struct cpu_state *)calloc((size_t)ncpus, sizeof(*pc->cpus));
  if (pc->cpus == NULL) {
    free(pc);
    return NULL;
  }
  for (i = 0; i < ncpus; i++)
    pc->cpus[i].warn.above_since = pc->cpus[i].gate.above_since = -1;
  pc->ncpus = ncpus;
  return pc;
}

void pmu_contention_free(struct pmu_contention *pc)
{
  if (pc == NULL)
    return;
  free(pc->cpus);
  free(pc);
}

static void machine_reset(struct machine *m, int on)
{
  m->below_run = 0;
  m->above_since = -1;
  m->on = (unsigned char)on;
}

/* One collect: @p enter counts toward turning on, @p clear toward turning off (a collect that
 * is neither keeps an on machine on and restarts its hold). */
static void machine_step(struct machine *m, int enter, int clear, const struct pmu_contention *pc)
{
  long long now;

  if (enter) {
    m->above_since = -1;
    if (!m->on && ++m->below_run >= (unsigned int)pc->cfg.window)
      m->on = 1;
    return;
  }
  m->below_run = 0;
  if (!m->on)
    return;
  if (!clear) {
    m->above_since = -1;
    return;
  }
  now = pc->cfg.clock_ns();
  if (m->above_since < 0)
    m->above_since = now;
  else if ((double)(now - m->above_since) >= pc->cfg.hold_s * NS_PER_S)
    machine_reset(m, 0);
}

int pmu_contention_feed(struct pmu_contention *pc, int cpu, const struct pmu_contention_sample *s)
{
  struct cpu_state *c;
  double t, ratio_flop = 1.0;
  int gp_low, flop_low;

  if (pc == NULL || s == NULL || cpu < 0 || cpu >= pc->ncpus)
    return 0;
  c = &pc->cpus[cpu];
  if (s->gp_enabled == 0 || !(s->solo_share > 0.0))
    return pc->cfg.gate && c->gate.on;
  t = pc->cfg.threshold;
  c->ratio_gp = (double)s->gp_running / ((double)s->gp_enabled * s->solo_share);
  if (s->flop_enabled > 0)
    ratio_flop = (double)s->flop_running / ((double)s->flop_enabled * s->solo_share);
  gp_low = c->ratio_gp < t;
  flop_low = s->flop_enabled > 0 && ratio_flop < t;
  c->measured = 1;
  if (!c->seeded) {
    c->seeded = 1;
    machine_reset(&c->warn, gp_low);
    machine_reset(&c->gate, pc->cfg.gate && gp_low && flop_low);
  } else {
    machine_step(&c->warn, gp_low, !gp_low, pc);
    if (pc->cfg.gate)
      machine_step(&c->gate, gp_low && flop_low, !gp_low && !flop_low, pc);
  }
  if (c->gate.on && !c->warn.on) /* the warn run is never shorter, so this only ends a gate */
    machine_reset(&c->gate, 0);
  return pc->cfg.gate && c->gate.on;
}

int pmu_contention_cpu_warned(const struct pmu_contention *pc, int cpu)
{
  return pc != NULL && cpu >= 0 && cpu < pc->ncpus && pc->cpus[cpu].warn.on;
}

int pmu_contention_cpu_gated(const struct pmu_contention *pc, int cpu)
{
  return pc != NULL && cpu >= 0 && cpu < pc->ncpus && pc->cpus[cpu].gate.on;
}

void pmu_contention_node_update(struct pmu_contention *pc, struct pmu_contention_node *out)
{
  int i, any_measured = 0, first;

  if (out == NULL)
    return;
  memset(out, 0, sizeof(*out));
  out->min_ratio = 1.0;
  if (pc == NULL)
    return;
  out->ncpus = pc->ncpus;
  for (i = 0; i < pc->ncpus; i++) {
    struct cpu_state *c = &pc->cpus[i];

    any_measured |= c->measured;
    out->contended_cpus += c->warn.on;
    out->gated_cpus += c->gate.on;
    if (c->warn.on && c->measured && c->ratio_gp < out->min_ratio)
      out->min_ratio = c->ratio_gp;
    c->measured = 0;
  }
  first = any_measured && !pc->node_seeded;
  pc->node_seeded |= any_measured;
  if (out->contended_cpus > 0 && !pc->was_contended)
    out->change = PMU_CONTENTION_ENTER;
  else if (out->contended_cpus == 0 && pc->was_contended)
    out->change = PMU_CONTENTION_LEAVE;
  out->seeded = out->change != PMU_CONTENTION_NONE && first;
  pc->was_contended = out->contended_cpus > 0;
}

/* 1 when a line last logged at @p last (have = ever logged) may be logged again at @p now. */
static int limit_allows(int have, long long last, long long now)
{
  return !have || (double)(now - last) >= MONITOR_RELEASE_HOURLY_SEC * NS_PER_S;
}

static void log_enter(const struct pmu_contention *pc, const struct pmu_contention_node *n,
                      const char *who)
{
  struct perf_holders h;
  char holders[256], span[64];

  perf_holders_scan(pc->cfg.proc_root, (int)getpid(), pc->cfg.clock_ns, &h);
  perf_holders_format(&h, holders, sizeof(holders));
  if (n->seeded)
    snprintf(span, sizeof(span), "on the first measured collect after begin");
  else
    snprintf(span, sizeof(span), "over %d collects", pc->cfg.window);
  monitor_log_warn("%s: PMU counters shared on %d of %d CPUs (running %d%% of solo %s); %s%s%s\n",
                   who, n->contended_cpus, n->ncpus, (int)(n->min_ratio * 100.0 + 0.5), span,
                   holders, pc->mode_note[0] != '\0' ? "; " : "", pc->mode_note);
}

enum pmu_contention_change pmu_contention_tick(struct pmu_contention *pc, const char *who)
{
  struct pmu_contention_node n;
  long long now;

  pmu_contention_node_update(pc, &n);
  if (n.change == PMU_CONTENTION_NONE)
    return n.change;
  now = pc->cfg.clock_ns();
  if (n.change == PMU_CONTENTION_ENTER) {
    g_rate.episode_logged = limit_allows(g_rate.have_warn, g_rate.last_warn, now);
    if (!g_rate.episode_logged) {
      monitor_release_fail_note(MONITOR_REL_FAIL_PMU_CONTENTION, 0);
      return n.change;
    }
    g_rate.have_warn = 1;
    g_rate.last_warn = now;
    log_enter(pc, &n, who);
    return n.change;
  }
  if (g_rate.episode_logged && limit_allows(g_rate.have_info, g_rate.last_info, now)) {
    g_rate.have_info = 1;
    g_rate.last_info = now;
    monitor_log_info("%s: PMU counters free again (all CPUs at or above %d%% of solo for "
                     "%.0f s)%s\n",
                     who, (int)(pc->cfg.threshold * 100.0 + 0.5), pc->cfg.hold_s,
                     pc->cfg.gate ? "; FLOP keys publish again" : "");
  }
  g_rate.episode_logged = 0;
  return n.change;
}

void pmu_contention_rate_reset_for_test(void)
{
  memset(&g_rate, 0, sizeof(g_rate));
}

/* monitor_daemon_collect_to_ring via its public callers: a `$` rotate or a job end (write_hdr)
 * forces COLLECT_FULL, so fast and slow keys emit as @full; a job begin keeps the phase it was
 * given. stats_runtime is stubbed so the test owns the phase. */
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ev.h>

#include "collect_tier.h"
#include "monitor_daemon.h"
#include "stats.h"
#include "stats_buffer.h"
#include "stats_runtime.h"
#include "test_stats_buffer_collect_stubs.h"

int stats_collect_on_changeover;

static char *g_payload;
static unsigned g_collect_calls;
static enum collect_phase g_collect_phase;
static const char *g_jobid_file_value = "-";

int stats_buffer_test_send_hook(struct stats_buffer *sf)
{
  free(g_payload);
  g_payload = strdup(sf->sf_data != NULL ? sf->sf_data : "");
  assert(g_payload != NULL);
  return 0;
}

/* With -Wl,--wrap=pscanf, the jobid file read returns g_jobid_file_value. */
int __real_pscanf(const char *path, const char *fmt, ...);
int __wrap_pscanf(const char *path, const char *fmt, ...)
{
  va_list ap;
  int n;

  if (path == NULL || jobid_file_path == NULL || strcmp(path, jobid_file_path) != 0)
    return __real_pscanf(path, fmt);
  va_start(ap, fmt);
  n = vsscanf(g_jobid_file_value, fmt, ap);
  va_end(ap);
  return n;
}

/* The daemon's sink finalizes into stats_buffer_collect; record the phase that collect saw. */
int stats_runtime_collect_cycle(FILE *profiler_stream, void *opaque,
                                const struct stats_sink_ops *sink, int require_selected)
{
  (void)profiler_stream;
  (void)require_selected;
  g_collect_calls++;
  g_collect_phase = collect_tier_get_phase();
  return sink->finalize(opaque);
}

void stats_runtime_set_collect_phase(enum collect_phase phase)
{
  collect_tier_set_phase(phase);
}

enum collect_phase stats_runtime_collect_phase_for_tick(double now_sec, long long *last_slow_slot,
                                                        double sample_freq_slow)
{
  (void)now_sec;
  (void)last_slow_slot;
  (void)sample_freq_slow;
  return collect_tier_get_phase();
}

int stats_runtime_daemon_ensure_types(void)
{
  return 0;
}

void stats_runtime_daemon_reset_types(void) {}

void stats_runtime_daemon_set_type_controls(const char *profile, const char *disable_list)
{
  (void)profile;
  (void)disable_list;
}

void hwdetect_invalidate_probe_cache(void) {}

#ifdef DEBUG
void stats_sentinel_debug_write_shm(void) {}
#endif

#ifdef MONITOR_SHARED_NODE_MULTI_JID
/* Only the sample timer reaches it; this test drives the rotate and jobid paths. */
void job_shared_emit_sample_burst(struct sf_ring_buffer *w)
{
  (void)w;
  assert(0);
}
#endif

static struct sf_ring_buffer g_ring;
static struct stats_buffer_collect_fixture g_fx;

static void arrange(enum collect_phase phase)
{
  const unsigned long long vals[2] = {11, 22};

  assert(stats_buffer_collect_fixture_init(&g_fx, "a,E b,E,R=S", vals, 2) == 0);
  collect_tier_set_enabled(1);
  collect_tier_set_phase(phase);
  free(g_payload);
  g_payload = NULL;
  g_collect_calls = 0;
}

/* The jobid file changed to @p value: queue the begin / end payload, then send it. */
static void jobid_change(const char *value)
{
  ev_stat st = {0};
  ev_timer send = {0};

  g_jobid_file_value = value;
  st.data = &g_ring;
  monitor_daemon_fd_cb(EV_DEFAULT, &st, 0);
  assert(g_ring.q_count == 1);
  send.data = &g_ring;
  monitor_daemon_send_timer_cb(EV_DEFAULT, &send, 0);
  assert(g_ring.q_count == 0);
}

static void assert_full_schema_payload(void)
{
  assert(g_payload != NULL && g_payload[0] == '$');
  assert(strstr(g_payload, "\n!host_tt a,E b,E,R=S") != NULL);
  assert(strstr(g_payload, "host_tt dev0 @full 11 22") != NULL);
  assert(strstr(g_payload, "@fast") == NULL);
}

static void test_rotate_forces_full_collect(void)
{
  arrange(COLLECT_FAST_ONLY);

  monitor_daemon_rotate_collect_flush(&g_ring);

  assert(g_collect_calls == 1 && g_collect_phase == COLLECT_FULL);
  assert(collect_tier_get_phase() == COLLECT_FULL);
  assert(g_ring.q_count == 0); /* rotate sends the `$` payload at once */
  assert_full_schema_payload();
  stats_buffer_collect_fixture_teardown(&g_fx);
}

static void test_job_begin_keeps_fast_phase(void)
{
  arrange(COLLECT_FAST_ONLY);

  jobid_change("job7");

  assert(g_collect_calls == 1 && g_collect_phase == COLLECT_FAST_ONLY);
  assert(collect_tier_get_phase() == COLLECT_FAST_ONLY);
  assert(g_payload != NULL && g_payload[0] != '$');
  assert(strstr(g_payload, "begin job7") != NULL);
  assert(strstr(g_payload, "\n!host_tt") == NULL);
  assert(strstr(g_payload, "host_tt dev0 @fast 11") != NULL);
  assert(strstr(g_payload, " 22") == NULL);
  stats_buffer_collect_fixture_teardown(&g_fx);
}

static void test_job_end_forces_full_collect(void)
{
  arrange(COLLECT_FAST_ONLY);

  jobid_change("-");

  assert(g_collect_calls == 1 && g_collect_phase == COLLECT_FULL);
  assert(collect_tier_get_phase() == COLLECT_FULL);
  assert(strstr(g_payload, "end job7") != NULL);
  assert_full_schema_payload();
  stats_buffer_collect_fixture_teardown(&g_fx);
}

int main(void)
{
  server = "127.0.0.1";
  max_buffer_size = 8;
  jobid_file_path = "/nonexistent/hpcperfstats_test_jobid";
  test_rotate_forces_full_collect();
  test_job_begin_keeps_fast_phase();
  test_job_end_forces_full_collect();
  ev_timer_stop(EV_DEFAULT, &sample_timer);
  free(g_payload);
  printf("test_monitor_daemon_write_hdr passed\n");
  return 0;
}

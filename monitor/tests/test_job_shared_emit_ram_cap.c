/* Shared-node multi-jid sample path with an unwritable spool: the ring keeps at most the RAM
 * fallback cap (newest samples, overwrite), never the spool record cap (buffer_hours). Discovery
 * runs over empty /proc and cgroup roots, so each sample tick inserts one idle '-' payload.
 * stats_runtime is stubbed so the test owns the collect. A header request (self-rotation re-plan)
 * before a burst queues one full `$` payload ahead of it. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ev.h>

#include "collect_tier.h"
#include "host_mem_job.h"
#include "monitor_daemon.h"
#include "stats.h"
#include "stats_buffer.h"
#include "stats_runtime.h"
#include "stats_spool.h"
#include "stats_text_format.h"
#include "test_rm_tree.h"
#include "test_stats_buffer_collect_stubs.h"

int stats_collect_on_changeover;

static int g_broker_up;

int stats_buffer_test_send_hook(struct stats_buffer *sf)
{
  (void)sf;
  return g_broker_up ? 0 : -1;
}

/* job_shared_emit runs one collect per burst without a sink and serializes each payload itself. */
int stats_runtime_collect_cycle(FILE *profiler_stream, void *opaque,
                                const struct stats_sink_ops *sink)
{
  (void)profiler_stream;
  return sink != NULL ? sink->finalize(opaque) : 0;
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

/* No host_mem_job type is registered, so job_shared_emit publishes no job memory rows. */
struct stats_type *stats_type_get(const char *name)
{
  (void)name;
  return NULL;
}

struct stats *get_current_stats(struct stats_type *type, const char *dev)
{
  (void)type;
  (void)dev;
  return NULL;
}

void host_mem_job_publish(struct stats *st, const struct job_cgroup_mem_kb *kb)
{
  (void)st;
  (void)kb;
}

#ifdef DEBUG
void stats_sentinel_debug_write_shm(void) {}
#endif

/* Empty discovery roots under a fresh TMPDIR root (into @p root) and a spool dir that is a regular
 * file, so the spool cannot open and every payload stays in the RAM ring; broker down. */
static void arrange_roots(char *root, size_t cap, char *spool, size_t spool_cap)
{
  const char *tmp = getenv("TMPDIR");
  FILE *f;

  assert(snprintf(root, cap, "%s/test_job_shared_emit_ram_cap.XXXXXX",
                  tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp") < (int)cap);
  assert(mkdtemp(root) != NULL);
  assert(setenv("HPCPERFSTATS_PROC_ROOT", root, 1) == 0);
  assert(setenv("HPCPERFSTATS_CGROUP_ROOT", root, 1) == 0);
  assert(snprintf(spool, spool_cap, "%s/spool", root) < (int)spool_cap);
  f = fopen(spool, "w");
  assert(f != NULL && fclose(f) == 0);
  server = "127.0.0.1";
  dumpfile_dir = spool;
  sample_freq = 600;
  send_freq = 300;
  allow_ring_buffer_overwrite = 1;
  g_broker_up = 0;
  monitor_daemon_conf_set_buffer_max(100000); /* spool record cap far above the RAM cap */
  monitor_daemon_spool_open_or_reload();
}

/* Sends the ring (broker up), then frees the fixture and the roots. */
static void drain_and_teardown(struct sf_ring_buffer *ring, struct stats_buffer_collect_fixture *fx,
                               const char *root)
{
  g_broker_up = 1;
  ring_buffer_resend_limited(ring, NULL, NULL, NULL, -1, -1, NULL);
  assert(ring->q_count == 0);
  stats_buffer_collect_fixture_teardown(fx);
  dumpfile_dir = NULL;
  server = NULL;
  assert(test_rm_tree(root) == 0);
}

static void test_unwritable_spool_caps_ring_at_ram_fallback(void)
{
  char root[512];
  char not_a_dir[sizeof(root) + 8];
  const unsigned long long vals[1] = {7};
  struct stats_buffer_collect_fixture fx;
  struct sf_ring_buffer ring;
  ev_timer tick;
  int expected_cap;
  int i;

  /* Arrange: empty discovery roots; the spool dir is a regular file, so the spool cannot open. */
  arrange_roots(root, sizeof(root), not_a_dir, sizeof(not_a_dir));
  assert(stats_buffer_collect_fixture_init(&fx, "a,E", vals, 1) == 0);
  memset(&ring, 0, sizeof(ring));
  memset(&tick, 0, sizeof(tick));
  tick.data = &ring;
  expected_cap = STATS_SPOOL_RAM_FALLBACK_SEC / 600;
  assert(monitor_daemon_ram_cap() == expected_cap);

  /* Act: more sample ticks than the RAM cap holds. */
  for (i = 0; i < expected_cap + 10; i++)
    monitor_daemon_sample_timer_cb(EV_DEFAULT, &tick, 0);

  /* Assert: every sample was built, the ring stopped at the RAM cap, nothing was spooled. */
  assert(ring.b_count == expected_cap + 10);
  assert(ring.q_count == expected_cap);
  assert(ring.f_count == 0);
  drain_and_teardown(&ring, &fx, root);
}

/* `$` payloads in the ring, oldest first; the first one's text into *@p first (may be NULL). */
static int count_header_payloads(const struct sf_ring_buffer *ring, const char **first)
{
  const struct sf_queue *node = ring->q_first;
  int i, n = 0;

  if (first != NULL)
    *first = NULL;
  for (i = 0; i < ring->q_count; i++, node = node->forward) {
    const char *data = node->sf->sf_data;

    if (data == NULL || data[0] != '$')
      continue;
    if (n++ == 0 && first != NULL)
      *first = data;
  }
  return n;
}

/* A header request (a self-rotation re-plan) before a shared-node burst: the tick first queues
 * one full `$` payload (the banner with the cpu_counter_mode line, every type's schema line),
 * then the burst; the request is consumed, so the next tick queues no header. */
static void test_header_request_before_burst_writes_one_full_header(void)
{
  char root[512];
  char not_a_dir[sizeof(root) + 8];
  const unsigned long long vals[1] = {7};
  struct stats_buffer_collect_fixture fx;
  struct sf_ring_buffer ring;
  ev_timer tick;
  const char *hdr;

  arrange_roots(root, sizeof(root), not_a_dir, sizeof(not_a_dir));
  assert(stats_buffer_collect_fixture_init(&fx, "a,E", vals, 1) == 0);
  memset(&ring, 0, sizeof(ring));
  memset(&tick, 0, sizeof(tick));
  tick.data = &ring;
  (void)stats_format_take_header_request();

  stats_format_request_header();
  monitor_daemon_sample_timer_cb(EV_DEFAULT, &tick, 0);
  assert(ring.q_count == 2 && count_header_payloads(&ring, &hdr) == 1);
  assert(hdr == ring.q_first->sf->sf_data); /* the header goes before the burst */
  assert(strstr(hdr, "\n$cpu_counter_mode ") != NULL);
  assert(strstr(hdr, "\n!host_tt ") != NULL);
  assert(!stats_format_take_header_request());

  monitor_daemon_sample_timer_cb(EV_DEFAULT, &tick, 0);
  assert(ring.q_count == 3 && count_header_payloads(&ring, NULL) == 1);
  drain_and_teardown(&ring, &fx, root);
}

int main(void)
{
  test_unwritable_spool_caps_ring_at_ram_fallback();
  test_header_request_before_burst_writes_one_full_header();
  printf("test_job_shared_emit_ram_cap: ok\n");
  return 0;
}

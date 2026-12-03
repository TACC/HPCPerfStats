/* Shared-node multi-jid sample path with an unwritable spool: the ring keeps at most the RAM
 * fallback cap (newest samples, overwrite), never the spool record cap (buffer_hours). Discovery
 * runs over empty /proc and cgroup roots, so each sample tick inserts one idle '-' payload.
 * stats_runtime is stubbed so the test owns the collect. */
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

static void test_unwritable_spool_caps_ring_at_ram_fallback(void)
{
  const char *tmp = getenv("TMPDIR");
  char root[512];
  char not_a_dir[sizeof(root) + 8];
  const unsigned long long vals[1] = {7};
  struct stats_buffer_collect_fixture fx;
  struct sf_ring_buffer ring;
  ev_timer tick;
  int expected_cap;
  int i;
  FILE *f;

  /* Arrange: empty discovery roots; the spool dir is a regular file, so the spool cannot open. */
  assert(snprintf(root, sizeof(root), "%s/test_job_shared_emit_ram_cap.XXXXXX",
                  tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp") < (int)sizeof(root));
  assert(mkdtemp(root) != NULL);
  assert(setenv("HPCPERFSTATS_PROC_ROOT", root, 1) == 0);
  assert(setenv("HPCPERFSTATS_CGROUP_ROOT", root, 1) == 0);
  assert(snprintf(not_a_dir, sizeof(not_a_dir), "%s/spool", root) < (int)sizeof(not_a_dir));
  f = fopen(not_a_dir, "w");
  assert(f != NULL && fclose(f) == 0);
  server = "127.0.0.1";
  dumpfile_dir = not_a_dir;
  sample_freq = 600;
  send_freq = 300;
  allow_ring_buffer_overwrite = 1;
  monitor_daemon_conf_set_buffer_max(100000); /* spool record cap far above the RAM cap */
  monitor_daemon_spool_open_or_reload();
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

  g_broker_up = 1;
  ring_buffer_resend_limited(&ring, NULL, NULL, -1, -1, NULL);
  assert(ring.q_count == 0);
  stats_buffer_collect_fixture_teardown(&fx);
  dumpfile_dir = NULL;
  server = NULL;
  assert(test_rm_tree(root) == 0);
}

int main(void)
{
  test_unwritable_spool_caps_ring_at_ram_fallback();
  printf("test_job_shared_emit_ram_cap: ok\n");
  return 0;
}

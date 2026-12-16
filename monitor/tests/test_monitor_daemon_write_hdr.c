/* monitor_daemon_collect_to_ring via its public callers: a `$` rotate or a job end (write_hdr)
 * forces COLLECT_FULL, so fast and slow keys emit as @full; a job begin keeps the phase it was
 * given. During a broker outage the RAM window spills to the disk spool; after it the spooled
 * backlog is sent before the RAM ring and its rotated `$` (oldest first), and the heap is trimmed
 * once when it drains.
 * stats_runtime is stubbed so the test owns the phase. */
#include <assert.h>
#include <limits.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <ev.h>

#include "collect_tier.h"
#include "monitor_daemon.h"
#include "monitor_log.h"
#include "monitor_options.h"
#include "stats.h"
#include "stats_buffer.h"
#include "stats_runtime.h"
#include "stats_spool.h"
#include "stats_text_format.h"
#include "test_rm_tree.h"
#include "test_stats_buffer_collect_stubs.h"

int stats_collect_on_changeover;

static char *g_payload;
static unsigned g_collect_calls;
static enum collect_phase g_collect_phase;
static const char *g_jobid_file_value = "-";
static int g_broker_down;
/* Per published body: 'S' for a `$` body or the number of sample rows it carries. */
static char g_bodies[64];
static unsigned g_malloc_trims;

static unsigned count_rows(const char *s)
{
  unsigned n = 0;

  while ((s = strstr(s, "host_tt dev0 ")) != NULL) {
    n++;
    s++;
  }
  return n;
}

int stats_buffer_test_send_hook(struct stats_buffer *sf)
{
  size_t used = strlen(g_bodies);

  if (g_broker_down)
    return -1;
  free(g_payload);
  g_payload = strdup(sf->sf_data != NULL ? sf->sf_data : "");
  assert(g_payload != NULL);
  assert(used + 2 < sizeof(g_bodies));
  g_bodies[used] = g_payload[0] == '$' ? 'S' : (char)('0' + count_rows(g_payload));
  g_bodies[used + 1] = '\0';
  return 0;
}

/* With -Wl,--wrap=malloc_trim, count the daemon's heap trims. */
int __wrap_malloc_trim(size_t pad);
int __wrap_malloc_trim(size_t pad)
{
  (void)pad;
  g_malloc_trims++;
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
                                const struct stats_sink_ops *sink)
{
  (void)profiler_stream;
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
  assert(strstr(g_payload, "\n$sentinels 4\n$cpu_counter_mode n/a auto rotated 1\n") != NULL);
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

static void tick(void (*cb)(struct ev_loop *, ev_timer *, int))
{
  ev_timer t = {0};

  t.data = &g_ring;
  cb(EV_DEFAULT, &t, 0);
}

#ifndef MONITOR_SHARED_NODE_MULTI_JID
/* A header request (a self-rotation re-plan changed G) turns the next sample into one full `$`
 * payload; the sample after it is an ordinary one again. */
static void test_header_request_makes_next_sample_a_header(void)
{
  arrange(COLLECT_FAST_ONLY);
  assert(g_ring.q_count == 0);

  stats_format_request_header();
  tick(monitor_daemon_sample_timer_cb);
  assert(g_collect_calls == 1 && g_collect_phase == COLLECT_FULL);
  assert(g_ring.q_count == 1);
  tick(monitor_daemon_send_timer_cb);
  assert(g_ring.q_count == 0);
  assert_full_schema_payload();

  collect_tier_set_phase(COLLECT_FAST_ONLY);
  tick(monitor_daemon_sample_timer_cb);
  assert(g_collect_calls == 2 && g_collect_phase == COLLECT_FAST_ONLY);
  tick(monitor_daemon_send_timer_cb);
  assert(g_payload != NULL && g_payload[0] != '$');
  assert(strstr(g_payload, "host_tt dev0 @fast 11") != NULL);
  stats_buffer_collect_fixture_teardown(&g_fx);
}
#endif

static unsigned long spooled(void)
{
  char path[PATH_MAX];
  struct stats_spool_config cfg = {0};
  struct stats_spool_counters c;
  struct stats_spool *sp;

  assert(snprintf(path, sizeof(path), "%s", dumpfile_dir) < (int)sizeof(path));
  cfg.dir = path;
  sp = stats_spool_open(&cfg);
  assert(sp != NULL);
  stats_spool_get_counters(sp, &c);
  assert(stats_spool_close(sp) == 0);
  return c.spooled;
}

/* H = 2 * ceil(send_freq / sample_freq) + 4 = 6 entries stay in RAM; older ones spill. */
static void test_outage_rotation_sends_spool_then_ring(void)
{
  static char dir[256];
  const char *tmp = getenv("TMPDIR");
  int resent_before;

  arrange(COLLECT_FULL);
  assert(snprintf(dir, sizeof(dir), "%s/test_write_hdr_spool.XXXXXX",
                  tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp") < (int)sizeof(dir));
  assert(mkdtemp(dir) != NULL);
  dumpfile_dir = dir;
  sample_freq = 30;
  send_freq = 30;
  monitor_daemon_spool_open_or_reload();

  g_broker_down = 1;
  for (int i = 0; i < 9; i++)
    tick(monitor_daemon_sample_timer_cb);
  assert(g_ring.q_count == 6);
  monitor_daemon_rotate_collect_flush(&g_ring);
  tick(monitor_daemon_send_timer_cb);
  assert(g_ring.q_count == 6);
  assert(g_ring.q->sf->sf_data[0] == '$');
  assert(g_malloc_trims == 0);

  g_broker_down = 0;
  g_bodies[0] = '\0';
  resent_before = g_ring.r_count;
  /* One tick drains it unless the runtime budget (slow under valgrind) cuts it short. */
  for (int i = 0; i < 10 && g_ring.r_count - resent_before < 10; i++)
    tick(monitor_daemon_send_timer_cb);
  /* Oldest first: the four spooled samples, then the five RAM samples, then the `$`. */
  assert(strcmp(g_bodies, "45S") == 0);
  assert(g_ring.q_count == 0);
  assert(g_malloc_trims == 1);
  tick(monitor_daemon_send_timer_cb);
  assert(g_malloc_trims == 1);

  /* Shutdown appends the RAM ring to the spool; the next open finds it. */
  g_broker_down = 1;
  tick(monitor_daemon_sample_timer_cb);
  monitor_daemon_spool_close(&g_ring);
  assert(g_ring.q_count == 0);
  assert(spooled() == 1);
  g_broker_down = 0;
  monitor_daemon_spool_open_or_reload();
  g_bodies[0] = '\0';
  tick(monitor_daemon_send_timer_cb);
  assert(strcmp(g_bodies, "1") == 0);
  monitor_daemon_spool_close(&g_ring);
  assert(test_rm_tree(dir) == 0);
  stats_buffer_collect_fixture_teardown(&g_fx);
}

static void write_conf(const char *path, const char *text)
{
  FILE *f = fopen(path, "w");

  assert(f != NULL);
  assert(fputs(text, f) >= 0);
  assert(fclose(f) == 0);
}

/* read_conf_file sets cpu_counter_mode and the pmu_contention_* keys from the conf, returns them
 * to their defaults when a line is removed or holds an invalid value (SIGHUP), keeps the running
 * values when the conf cannot be opened, and applies the hold floor after the whole conf. */
static void test_conf_reload_cpu_counter_mode(void)
{
  const char *tmp = getenv("TMPDIR");
  char path[PATH_MAX];
  int fd;
  int saved_buffer = max_buffer_size;

  snprintf(path, sizeof(path), "%s/hpcperfstats_conf_XXXXXX",
           tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp");
  fd = mkstemp(path);
  assert(fd >= 0);
  close(fd);
  conf_file_name = path;

  write_conf(path, "cpu_counter_mode reduced\n");
  assert(read_conf_file() == 0);
  assert(cpu_counter_mode == CPU_COUNTER_MODE_REDUCED);

  write_conf(path, "# cpu_counter_mode removed\n");
  assert(read_conf_file() == 0);
  assert(cpu_counter_mode == CPU_COUNTER_MODE_AUTO);

  /* Keys in any order: the hold floor reads sample_freq_slow after the whole conf. */
  write_conf(path, "pmu_contention_hold 1200\npmu_contention_window 4\n"
                   "pmu_contention_threshold 0.8\nsample_freq_slow 900\n");
  assert(read_conf_file() == 0);
  assert(pmu_contention_window == 4 && pmu_contention_threshold == 0.8);
  assert(pmu_contention_hold == 1200.0 && pmu_contention_hold_effective == 1200.0);
  write_conf(path, "pmu_contention_hold 300\nsample_freq_slow 900\n");
  assert(read_conf_file() == 0);
  assert(pmu_contention_hold == 300.0 && pmu_contention_hold_effective == 900.0);
  /* Lines removed: every key back to its default; no hold line floors at max(600, slow). */
  write_conf(path, "sample_freq_slow 60\n");
  assert(read_conf_file() == 0);
  assert(pmu_contention_window == PMU_CONTENTION_WINDOW_DEFAULT);
  assert(pmu_contention_threshold == PMU_CONTENTION_THRESHOLD_DEFAULT);
  assert(pmu_contention_hold == 0.0 && pmu_contention_hold_effective == 600.0);
  /* An invalid value on reload gives the default, not the previous value. */
  write_conf(path, "pmu_contention_window 4\npmu_contention_hold 1200\n");
  assert(read_conf_file() == 0);
  write_conf(path, "pmu_contention_window 0\npmu_contention_hold abc\n");
  assert(read_conf_file() == 0);
  assert(pmu_contention_window == PMU_CONTENTION_WINDOW_DEFAULT);
  assert(pmu_contention_hold == 0.0 && pmu_contention_hold_effective == 600.0);

  write_conf(path, "cpu_counter_mode full\npmu_contention_window 5\n");
  assert(read_conf_file() == 0);
  assert(cpu_counter_mode == CPU_COUNTER_MODE_FULL);

  /* The unreadable-conf info line ends in a newline, so the next log line starts on its own. */
  char *log_buf = NULL;
  size_t log_len = 0;
  FILE *log = open_memstream(&log_buf, &log_len);
  FILE *saved_log = monitor_log_get_stream();
  assert(log != NULL);
  monitor_log_set_stream(log);
  assert(unlink(path) == 0);
  assert(read_conf_file() == -1);
  assert(cpu_counter_mode == CPU_COUNTER_MODE_FULL);
  assert(pmu_contention_window == 5);
  monitor_log_set_stream(saved_log);
  assert(fclose(log) == 0);
  assert(strncmp(log_buf, "Can not open config file: ", 26) == 0);
  assert(log_len > 0 && log_buf[log_len - 1] == '\n');
  free(log_buf);

  conf_file_name = NULL;
  cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
  monitor_options_pmu_contention_conf_reset();
  sample_freq_slow = 600;
  max_buffer_size = saved_buffer;
}

int main(void)
{
  server = "127.0.0.1";
  max_buffer_size = 8;
  jobid_file_path = "/nonexistent/hpcperfstats_test_jobid";
  test_rotate_forces_full_collect();
  test_job_begin_keeps_fast_phase();
  test_job_end_forces_full_collect();
#ifndef MONITOR_SHARED_NODE_MULTI_JID
  test_header_request_makes_next_sample_a_header();
#endif
  test_outage_rotation_sends_spool_then_ring();
  test_conf_reload_cpu_counter_mode();
  ev_timer_stop(EV_DEFAULT, &sample_timer);
  free(g_payload);
  printf("test_monitor_daemon_write_hdr passed\n");
  return 0;
}

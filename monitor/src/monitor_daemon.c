/* hpcperfstatsd daemon core: RAM ring and disk spool, timers, jobid transitions, config reload. */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <math.h>
#include <limits.h>
#include <stdint.h>
#include <sys/fcntl.h>
#include <sys/statvfs.h>
#include <ev.h>
#ifdef __GLIBC__
#include <malloc.h>
#endif

#include "daemonize.h"
#include "monitor_cli.h"
#include "monitor_daemon.h"
#include "fileio.h"
#include "string1.h"
#include "stats.h"
#include "collect_tier.h"
#include "dcgm_watch_policy.h"
#include "stats_buffer.h"
#include "stats_buffer_debug_shm.h"
#include "stats_buffer_rmq_policy.h"
#include "trace.h"
#include "pscanf.h"
#include "hwdetect.h"
#include "monitor_timing.h"
#include "monitor_jobid_watch.h"
#include "monitor_log.h"
#include "monitor_options.h"
#include "monitor_release_log.h"
#include "spool_headroom.h"
#include "stats_sink.h"
#include "stats_spool.h"
#include "stats_runtime.h"
#include "stats_text_format.h"
#ifdef MONITOR_SHARED_NODE_MULTI_JID
#include "job_shared_emit.h"
#endif

char *app_name = NULL;
char *conf_file_name = NULL;
FILE *log_stream = NULL;
char *server = NULL;
char *queue = (char *)monitor_cli_lit_queue;
char *port = (char *)monitor_cli_lit_port;
char *rmq_user = (char *)monitor_cli_lit_rmq_user;
char *rmq_password = (char *)monitor_cli_lit_rmq_password;
char *dumpfile_dir = (char *)monitor_cli_lit_dumpfile_dir;
char *jobid_file_path = (char *)monitor_cli_lit_jobid_file_path;
double sample_freq = 30;
double sample_freq_slow = 600;
double send_freq = 300;
double buffer_hours = 48.0;
double rmq_confirm_timeout = STATS_BUFFER_RMQ_CONFIRM_TIMEOUT_DEFAULT_SEC;
int enable_slow_tier = 1;
enum cpu_counter_mode cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
int pmu_contention_window = PMU_CONTENTION_WINDOW_DEFAULT;
double pmu_contention_threshold = PMU_CONTENTION_THRESHOLD_DEFAULT;
double pmu_contention_hold = 0.0;
double pmu_contention_hold_effective = PMU_CONTENTION_HOLD_DEFAULT_S;
char *collection_profile = NULL;
char *disable_types = NULL;
char *intel_gpu_backend = NULL;
int max_buffer_size = 0;
int allow_ring_buffer_overwrite = 1;
ev_timer sample_timer;
ev_timer send_timer;
ev_timer rotate_timer;
ev_timer hourly_status_timer;
static int max_buffer_size_explicit = 0;
static double sample_timer_period = 300.0;
static unsigned long g_payload_build_drop_count;
static unsigned long g_ring_insert_fail_count;
static struct stats_spool *g_spool;
/* The spool's directory and record cap, to reopen it when a reload changes them. */
static char *g_spool_dir;
static long g_spool_record_cap;
/* Set while unsent samples sit in the spool or beyond the RAM window; cleared with one heap trim
 * when they have all been sent. */
static int g_backlog;
/* Ring inserts per send call (reset with the spool settings), the insert counters and monotonic
 * time of the previous send call, and the headroom that call reported. */
static struct spool_headroom_window g_headroom_window;
static unsigned long long g_headroom_last_records;
static unsigned long long g_headroom_last_bytes;
static long g_headroom_last_us = -1;
static struct spool_headroom g_headroom = {.bind = SPOOL_HEADROOM_BIND_WARMUP,
                                           .disk_avail_bytes = -1};
static long long monitor_daemon_last_slow_slot = -1;
/* CLOCK_REALTIME start of the last sample-timer collect (NAN: none yet). */
static double monitor_daemon_sample_served_at = NAN;

char jobid[80] = "-";
int nr_cpus;
int n_pmcs;
processor_t processor = PROCESSOR_UNKNOWN;

static long monitor_daemon_monotonic_us(void)
{
  struct timespec ts;

  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
    return -1;
  return (long)ts.tv_sec * 1000000L + (long)ts.tv_nsec / 1000L;
}

static double monitor_daemon_get_realtime_now(void)
{
  struct timespec ts;
  if (clock_gettime(CLOCK_REALTIME, &ts) != 0)
    return 0.0;
  return (double)ts.tv_sec + ((double)ts.tv_nsec / 1000000000.0);
}

static void monitor_daemon_log_resend_stats(int q_before, int processed_entries, long elapsed_us,
                                            int had_error, int queue_remaining)
{
#ifdef DEBUG
  if (!had_error && q_before <= 0)
    return;

  monitor_log_info("ring resend: before=%d processed=%d left=%d elapsed_us=%ld status=%d\n",
                   q_before, processed_entries, queue_remaining, elapsed_us, had_error);
#else
  /* Release: first-fail once; further failures only increment hourly counters. */
  if (!had_error) {
    monitor_release_fail_clear(MONITOR_REL_FAIL_RING_RESEND);
    return;
  }
  if (monitor_release_fail_note(MONITOR_REL_FAIL_RING_RESEND, monitor_release_log_first_only()))
    monitor_log_info(
        "ring resend: before=%d processed=%d left=%d elapsed_us=%ld status=%d (count=%lu)\n",
        q_before, processed_entries, queue_remaining, elapsed_us, had_error,
        monitor_release_fail_count(MONITOR_REL_FAIL_RING_RESEND));
#endif
}

static void monitor_daemon_log_timer_drift(const char *name, double now_s, double expected_period_s,
                                           double *last_fire_s)
{
  double delta;

  if (last_fire_s == NULL || expected_period_s <= 0.0)
    return;
  if (*last_fire_s <= 0.0) {
    *last_fire_s = now_s;
    return;
  }
  delta = now_s - *last_fire_s;
  *last_fire_s = now_s;
  if (delta <= expected_period_s * 2.0)
    return;
  monitor_log_warn("%s timer drift detected: delta=%.3fs expected=%.3fs\n", name, delta,
                   expected_period_s);
}

static void monitor_daemon_log_ring_resend_line(void)
{
#ifdef DEBUG
  monitor_log_info("Resending stats in the ring buffer\n");
#else
  /* Silent in release; hourly rollup covers send progress. */
#endif
}

struct stats_buffer *monitor_daemon_alloc_stats_buffer(void)
{
  struct stats_buffer *sf = malloc(sizeof(*sf));
  if (sf == NULL) {
    ERROR("Failed allocating stats buffer\n");
    return NULL;
  }
  if (stats_buffer_open(sf, server, port, queue, rmq_user, rmq_password) < 0) {
    ERROR("Failed opening data buffer : %m\n");
    free(sf);
    return NULL;
  }
  return sf;
}

static int monitor_daemon_buffer_size_for_hours(double sfreq, double hours)
{
  double slots;
  if (sfreq <= 0.0)
    sfreq = 1.0;
  if (hours <= 0.0)
    hours = 1.0;
  slots = ceil((hours * 3600.0) / sfreq);
  if (slots < 1.0)
    slots = 1.0;
  if (slots > (double)INT_MAX)
    slots = (double)INT_MAX;
  return (int)slots;
}

static void monitor_daemon_apply_dynamic_buffer_size_if_needed(void)
{
  if (max_buffer_size_explicit)
    return;
  max_buffer_size = monitor_daemon_buffer_size_for_hours(sample_freq, buffer_hours);
}

/* RAM window: entries kept in RAM before the oldest spills to the spool, about two send
 * intervals plus slack for job begin/end, `$` rotation and reload payloads. */
static int monitor_daemon_ram_window(void)
{
  double sends = ceil(send_freq / sample_freq);

  return sends < (double)(INT_MAX / 4) ? 2 * (int)sends + 4 : INT_MAX / 2;
}

/* RAM cap while the spool cannot be written: the fallback hours of samples, never under the
 * window so spilling can resume. */
int monitor_daemon_ram_cap(void)
{
  int cap =
      monitor_daemon_buffer_size_for_hours(sample_freq, STATS_SPOOL_RAM_FALLBACK_SEC / 3600.0);
  int window = monitor_daemon_ram_window();

  return cap > window ? cap : window + 1;
}

static void monitor_daemon_spill_ram_window(struct sf_ring_buffer *w)
{
  if (w->q_count > monitor_daemon_ram_window())
    (void)ring_buffer_spill(w, g_spool, monitor_daemon_ram_window());
}

static void monitor_daemon_headroom_reset(void)
{
  spool_headroom_window_reset(&g_headroom_window);
  g_headroom_last_us = monitor_daemon_monotonic_us();
}

/* Free bytes of the spool directory's filesystem, -1 when unknown. */
static long long monitor_daemon_spool_disk_avail(void)
{
  struct statvfs vfs;
  unsigned long long avail;

  if (g_spool_dir == NULL || statvfs(g_spool_dir, &vfs) != 0)
    return -1;
  avail = (unsigned long long)vfs.f_bavail * vfs.f_frsize;
  return avail < (unsigned long long)LLONG_MAX ? (long long)avail : LLONG_MAX;
}

/* Add the ring inserts since the previous send call to the rate window, compute the headroom
 * (one statvfs) and format this call's `%spool` line into buf. Returns buf, or NULL when the
 * line does not fit. */
static const char *monitor_daemon_headroom_trailer(const struct sf_ring_buffer *w,
                                                   const struct stats_spool_counters *spool,
                                                   char *buf, size_t len)
{
  double span = sample_freq_slow > 2.0 * send_freq ? sample_freq_slow : 2.0 * send_freq;
  long now_us = monitor_daemon_monotonic_us();
  struct spool_headroom_in in = {0};

  if (now_us >= 0 && g_headroom_last_us >= 0)
    spool_headroom_window_add(&g_headroom_window, w->in_records - g_headroom_last_records,
                              w->in_bytes - g_headroom_last_bytes,
                              (double)(now_us - g_headroom_last_us) / 1e6, span);
  g_headroom_last_us = now_us;
  g_headroom_last_records = w->in_records;
  g_headroom_last_bytes = w->in_bytes;
  in.t = monitor_daemon_get_realtime_now();
  in.ram_records = w->q_count;
  in.spooled_records = (long long)spool->spooled;
  in.cap_records = g_spool_record_cap;
  in.ram_cap = monitor_daemon_ram_cap();
  in.spool_bytes = spool->bytes;
  in.guard_bytes = STATS_SPOOL_BYTE_GUARD;
  in.disk_avail_bytes = monitor_daemon_spool_disk_avail();
  in.dropped = spool->dropped;
  /* Without a spool every sample stays in the RAM ring, as when its appends fail. */
  in.fallback = spool->fallback || g_spool == NULL;
  in.span_s = span;
  spool_headroom_compute(&in, &g_headroom_window, &g_headroom);
  return spool_headroom_format(&g_headroom, buf, len) > 0 ? buf : NULL;
}

/* Send the spool, then the RAM ring, within one budget (oldest first); save the spool cursor once,
 * and trim the heap once when a backlog has drained. */
static void monitor_daemon_resend_ring_buffer_if_nonempty(struct sf_ring_buffer *w)
{
  long started_us;
  long elapsed_us;
  int q_before;
  int processed = 0;
  int max_batches = STATS_BUFFER_RMQ_RESEND_MAX_BATCHES;
  long runtime_budget_us = STATS_BUFFER_RMQ_RESEND_RUNTIME_US;
  struct stats_spool_counters spool;
  struct stats_buffer *conn = NULL;
  unsigned long depth;
  char trailer_buf[SPOOL_HEADROOM_MARK_MAX];
  const char *trailer;

  stats_spool_get_counters(g_spool, &spool);
  if (!stats_spool_empty(g_spool) || w->q_count > monitor_daemon_ram_window())
    g_backlog = 1;
  if (w->q_count <= 0 && stats_spool_empty(g_spool))
    return;
  /* One trailer for every message of this call. */
  trailer = monitor_daemon_headroom_trailer(w, &spool, trailer_buf, sizeof(trailer_buf));
  /* Spooled records go out with the current host, port, queue and credentials. */
  if (!stats_spool_empty(g_spool))
    conn = monitor_daemon_alloc_stats_buffer();
  q_before = w->q_count;
  depth = (unsigned long)q_before + spool.spooled;
  stats_buffer_rmq_choose_resend_limits(stats_buffer_rmq_in_recovery(),
                                        depth > INT_MAX ? INT_MAX : (int)depth, &max_batches,
                                        &runtime_budget_us);
  started_us = monitor_daemon_monotonic_us();
  monitor_daemon_log_ring_resend_line();
  ring_buffer_resend_limited(w, g_spool, conn, trailer, max_batches, runtime_budget_us, &processed);
  elapsed_us = (started_us > 0) ? monitor_daemon_monotonic_us() - started_us : -1;
  (void)stats_spool_save_cursor(g_spool);
  if (conn != NULL) {
    stats_buffer_close(conn);
    free(conn);
  }
  monitor_daemon_log_resend_stats(q_before, processed, elapsed_us, w->status, w->q_count);
  if (g_backlog && w->q_count == 0 && stats_spool_empty(g_spool)) {
    g_backlog = 0;
#ifdef __GLIBC__
    malloc_trim(0);
#endif
  }
}

void monitor_daemon_conf_set_buffer_max(int value)
{
  max_buffer_size = value;
  max_buffer_size_explicit = 1;
}

static void monitor_daemon_jobid_assign(char *dest, size_t dest_len, const char *src)
{
  if (dest == NULL || dest_len == 0)
    return;
  snprintf(dest, dest_len, "%s", (src != NULL && src[0] != '\0') ? src : "-");
}

void monitor_daemon_reanchor_sample_timer(struct ev_loop *loop, double period)
{
  double wait;

  sample_timer_period = monitor_timing_normalize_period(period);
  /* libev counts the delay from the cached ev_now(), which predates the collect. */
  wait = monitor_timing_reanchor_wait(ev_now(loop), monitor_daemon_get_realtime_now(),
                                      monitor_daemon_sample_served_at, sample_timer_period);

  ev_timer_stop(loop, &sample_timer);
  ev_timer_set(&sample_timer, wait, 0.0);
  ev_timer_start(loop, &sample_timer);
}

void monitor_daemon_finalize_runtime_settings(void)
{
  const char *profile_env = getenv("HPCPERFSTATS_COLLECTION_PROFILE");
  int hold_floored;

  if (!isfinite(sample_freq) || sample_freq <= 0.0)
    sample_freq = 1.0;
  if (sample_freq < 0.1)
    sample_freq = 0.1;
  if (!isfinite(sample_freq_slow) || sample_freq_slow <= 0.0)
    sample_freq_slow = sample_freq;
  if (sample_freq_slow < sample_freq)
    sample_freq_slow = sample_freq;
  if (!isfinite(send_freq) || send_freq <= 0.0)
    send_freq = 1.0;
  if (send_freq < 0.1)
    send_freq = 0.1;
  if (!isfinite(buffer_hours) || buffer_hours <= 0.0)
    buffer_hours = 1.0;
  if (collection_profile == NULL && profile_env != NULL && *profile_env != '\0')
    collection_profile = strdup(profile_env);
  if (collection_profile == NULL)
    collection_profile = strdup("default");
  if (collection_profile != NULL) {
    str_trim_inplace(collection_profile);
    if (collection_profile[0] == '\0' ||
        (strcmp(collection_profile, "default") != 0 && strcmp(collection_profile, "minimal") != 0 &&
         strcmp(collection_profile, "full") != 0)) {
      monitor_log_warn("%s: invalid collection_profile `%s`; using `default`\n",
                       app_name != NULL ? app_name : "hpcperfstatsd", collection_profile);
      free(collection_profile);
      collection_profile = strdup("default");
    }
  }
  if (disable_types != NULL)
    str_trim_inplace(disable_types);
  stats_runtime_daemon_set_type_controls(collection_profile, disable_types);
  dcgm_watch_policy_set_interval(sample_freq); /* before types prepare: start and SIGHUP */
  collect_tier_set_enabled(enable_slow_tier);
  monitor_daemon_apply_dynamic_buffer_size_if_needed();
  /* After the whole conf: keys come in any order, and the hold floor needs sample_freq_slow. */
  pmu_contention_hold_effective =
      pmu_contention_effective_hold(pmu_contention_hold, sample_freq_slow, &hold_floored);
  if (hold_floored)
    monitor_log_warn("%s: pmu_contention_hold %.0f is below sample_freq_slow %.0f; using %.0f\n",
                     app_name != NULL ? app_name : "hpcperfstatsd", pmu_contention_hold,
                     sample_freq_slow, pmu_contention_hold_effective);
}

int read_conf_file(void)
{
  FILE *conf_file_fd = NULL;

  if (conf_file_name == NULL) {
    monitor_daemon_finalize_runtime_settings();
    return 0;
  }

  conf_file_fd = file_fopen_read(conf_file_name);
  if (conf_file_fd == NULL) {
    monitor_log_info("Can not open config file: %s, error: %s\n", conf_file_name, strerror(errno));
    return -1;
  }
  /* Only an opened conf resets them, so a removed line means the default (auto for
   * cpu_counter_mode) and an unreadable conf on SIGHUP keeps the running values. */
  cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
  monitor_options_pmu_contention_conf_reset();

  char *line_buf = NULL;
  size_t line_buf_size = 0;
  while (getline(&line_buf, &line_buf_size, conf_file_fd) >= 0) {
    char *line = line_buf;
    char *key;

    str_trim_inplace(line_buf);
    if (line_buf[0] == '\0')
      continue;
    key = strsep(&line, " :\t=");
    if (key == NULL || line == NULL)
      continue;
    str_trim_inplace(key);
    str_trim_inplace(line);
    if (key[0] == '\0')
      continue;
    monitor_options_apply_daemon_conf_kv(key, line);
  }
  free(line_buf);
  fclose(conf_file_fd);
  monitor_daemon_finalize_runtime_settings();
  return 0;
}

void monitor_daemon_spool_open_or_reload(void)
{
  struct stats_spool_config cfg = {0};
  char *dir;

  /* Start and every reload: the rate may change with the conf, so it is measured again. */
  monitor_daemon_headroom_reset();
  if (g_spool != NULL && dumpfile_dir != NULL && g_spool_dir != NULL &&
      strcmp(g_spool_dir, dumpfile_dir) == 0 && g_spool_record_cap == max_buffer_size)
    return;
  /* Closing keeps the files and the cursor; the reopen indexes them under the new settings. */
  (void)stats_spool_close(g_spool);
  g_spool = NULL;
  free(g_spool_dir);
  g_spool_dir = NULL;
  if (dumpfile_dir == NULL || (dir = strdup(dumpfile_dir)) == NULL) {
    monitor_log_error("Cannot open the spool: no dump directory or out of memory\n");
    return;
  }
  cfg.dir = dir;
  cfg.record_cap = max_buffer_size;
  g_spool = stats_spool_open(&cfg);
  if (g_spool == NULL) {
    monitor_log_error("Cannot open the spool under %s\n", dir);
    free(dir);
    return;
  }
  g_spool_dir = dir;
  g_spool_record_cap = max_buffer_size;
}

void monitor_daemon_spool_close(struct sf_ring_buffer *w)
{
  int n, rc;

  /* Messages still awaiting the broker's ack are spooled with the rest (sent again at start). */
  ring_buffer_rewind_unconfirmed(w, g_spool);
  n = w->q_count;
  rc = ring_buffer_spill(w, g_spool, 0);

  if (rc < 0)
    monitor_log_error("Cannot spool %d unsent sample(s) at shutdown (%s); they are lost\n",
                      w->q_count, strerror(-rc));
  else if (n > 0)
    monitor_log_info("Spooled %d unsent sample(s) at shutdown\n", n);
  if ((rc = stats_spool_close(g_spool)) < 0)
    monitor_log_error("Spool close failed: %s\n", strerror(-rc));
  g_spool = NULL;
  free(g_spool_dir);
  g_spool_dir = NULL;
}

static int monitor_daemon_sink_finalize_stats_buffer(void *opaque)
{
  struct stats_buffer *sf = opaque;

  if (sf == NULL)
    return -1;
  return stats_buffer_collect(sf);
}

static const struct stats_sink_ops monitor_daemon_stats_collect_sink = {
    .finalize = monitor_daemon_sink_finalize_stats_buffer,
};

static int send_stats_buffer(struct stats_buffer *sf)
{
  return stats_runtime_collect_cycle(monitor_log_get_stream(), sf,
                                     &monitor_daemon_stats_collect_sink);
}

static void monitor_daemon_collect_to_ring(struct sf_ring_buffer *w, int write_hdr,
                                           const char *mark_line)
{
  struct stats_buffer *sf;

  if (w == NULL)
    return;
  sf = monitor_daemon_alloc_stats_buffer();
  int rc;
  if (sf == NULL)
    return;
  /* `$`/schema and job-boundary payloads must be complete: force a full collect
   * so every key (fast + slow) is present and emitted as @full. */
  if (write_hdr) {
    stats_runtime_set_collect_phase(COLLECT_FULL);
    stats_wr_hdr(sf);
  }
  if (mark_line != NULL)
    stats_buffer_mark(sf, "%s", mark_line);
  w->b_count++;
  stats_collect_on_changeover = write_hdr ? 1 : 0;
  w->status = send_stats_buffer(sf);
  stats_collect_on_changeover = 0;
  if (w->status < 0) {
    g_payload_build_drop_count++;
    ERROR("Failed building stats payload. Dropping sample (drops=%lu)\n",
          g_payload_build_drop_count);
    stats_buffer_close(sf);
    free(sf);
    return;
  }
  if (stats_buffer_debug_shm_schema_wanted(write_hdr, 1))
    stats_buffer_debug_shm_write_payload(sf, STATS_BUFFER_DEBUG_SHM_PAYLOAD_SCHEMA);
  else if (stats_buffer_debug_shm_sample_wanted(write_hdr, 1)) {
    enum stats_row_tier tier = stats_buffer_payload_row_tier(sf);

    stats_buffer_debug_shm_burst_begin();
    stats_buffer_debug_shm_burst_append(sf);
    stats_buffer_debug_shm_write_sample(sf, tier);
    stats_buffer_debug_shm_burst_commit(tier);
  }
#ifdef DEBUG
  stats_sentinel_debug_write_shm();
#endif
  rc = ring_buffer_insert(sf, w, monitor_daemon_ram_cap(), allow_ring_buffer_overwrite);
  if (rc < 0) {
    g_ring_insert_fail_count++;
    ERROR("Failed adding stats to ring buffer (failures=%lu). Dropping sample\n",
          g_ring_insert_fail_count);
    stats_buffer_close(sf);
    free(sf);
    return;
  }
  monitor_daemon_spill_ram_window(w);
}

static void print_buffer_status(struct sf_ring_buffer *w)
{
#ifdef DEBUG
  char trailer[SPOOL_HEADROOM_MARK_MAX];

  /* The last %spool line sent, whole (its "\n" ends the message). */
  if (spool_headroom_format(&g_headroom, trailer, sizeof(trailer)) < 0)
    snprintf(trailer, sizeof(trailer), "-\n");
  /* One fprintf: fewer lock/syscall round-trips than seven separate prints. */
  monitor_log_info(
      "status = %d, allow_overwrite = %d\n"
      "#acc_processed = %d, #cur_buffered = %d/%d, #acc_succ_sent = %d, #acc_succ_resent = %d\n"
      "#acc_deleted = %d, #acc_spooled = %d\n"
      "spool trailer = %s",
      w->status, allow_ring_buffer_overwrite, w->b_count, w->q_count, monitor_daemon_ram_window(),
      w->s_count, w->r_count, w->d_count, w->f_count, trailer);
#else
  (void)w; /* Release: hourly_status_timer replaces tick-based status chatter. */
#endif
}

void monitor_daemon_hourly_status_cb(struct ev_loop *loop, ev_timer *w_, int revents)
{
  struct sf_ring_buffer *w = (struct sf_ring_buffer *)w_->data;
  unsigned long rmq_c = 0, rmq_q = 0, rmq_p = 0;
  unsigned long d_c = 0, d_q = 0, d_p = 0;
  unsigned long ring_c = 0, ib_c = 0, nv_c = 0, opa_c = 0;
  unsigned long d_ring = 0, d_ib = 0, d_nv = 0;
  unsigned long d_opa = 0;
  unsigned long pmu_c = monitor_release_fail_count(MONITOR_REL_FAIL_PMU_CONTENTION), d_pmu;
  char sentinels[512];
  struct stats_spool_counters spool;
  static unsigned long prev_c, prev_q, prev_p;
  static unsigned long prev_ring, prev_ib, prev_nv, prev_opa, prev_pmu;
  static int have_prev;

  (void)loop;
  (void)revents;
  if (w == NULL)
    return;

  stats_buffer_rmq_get_failure_counts(&rmq_c, &rmq_q, &rmq_p);
  monitor_release_fail_get_counts(&ring_c, &ib_c, &nv_c, &opa_c);
  if (have_prev) {
    monitor_release_log_failure_deltas(prev_c, prev_q, prev_p, rmq_c, rmq_q, rmq_p, &d_c, &d_q,
                                       &d_p);
    monitor_release_log_failure_deltas(prev_ring, prev_ib, prev_nv, ring_c, ib_c, nv_c, &d_ring,
                                       &d_ib, &d_nv);
    d_opa = opa_c - prev_opa;
    d_pmu = pmu_c - prev_pmu;
  } else {
    d_c = rmq_c;
    d_q = rmq_q;
    d_p = rmq_p;
    d_ring = ring_c;
    d_ib = ib_c;
    d_nv = nv_c;
    d_opa = opa_c;
    d_pmu = pmu_c;
  }
  prev_c = rmq_c;
  prev_q = rmq_q;
  prev_p = rmq_p;
  prev_ring = ring_c;
  prev_ib = ib_c;
  prev_nv = nv_c;
  prev_opa = opa_c;
  prev_pmu = pmu_c;
  have_prev = 1;
  stats_spool_get_counters(g_spool, &spool);

  monitor_log_info("hourly status: buffered=%d/%d processed=%d sent=%d resent=%d "
                   "rmq_fail_delta connect=%lu queue=%lu publish=%lu "
                   "(total connect=%lu queue=%lu publish=%lu) "
                   "ring_resend_fail_delta=%lu ib_mad_fail_delta=%lu nvidia_zero_delta=%lu "
                   "opa_mad_fail_delta=%lu pmu_contention_enter_delta=%lu "
                   "(total ring_resend=%lu ib_mad=%lu nvidia_zero=%lu opa_mad=%lu "
                   "pmu_contention_enter=%lu) "
                   "spooled=%lu spool_bytes=%llu spool_dropped=%lu spool_fallback=%d "
                   "spool_bad=%lu spool_left_s=%lld\n",
                   w->q_count, monitor_daemon_ram_window(), w->b_count, w->s_count, w->r_count, d_c,
                   d_q, d_p, rmq_c, rmq_q, rmq_p, d_ring, d_ib, d_nv, d_opa, d_pmu, ring_c, ib_c,
                   nv_c, opa_c, pmu_c, spool.spooled, spool.bytes, spool.dropped, spool.fallback,
                   spool.bad, g_headroom.left_s);
  if (monitor_release_sentinel_summary(sentinels, sizeof(sentinels)) > 0)
    monitor_log_info("hourly %s\n", sentinels);
}

void monitor_daemon_rotate_collect_flush(struct sf_ring_buffer *w)
{
  monitor_daemon_collect_to_ring(w, 1, NULL);
  /*
   * Schema/`$` payloads must reach RabbitMQ promptly, or archives stay stale until the first
   * send_timer tick (send_freq can be hundreds of seconds) after daemon restart or periodic rotate.
   */
  monitor_daemon_resend_ring_buffer_if_nonempty(w);
}

void monitor_daemon_rotate_timer_cb(struct ev_loop *loop, ev_timer *w_, int revents)
{
  (void)loop;
  (void)revents;
  struct sf_ring_buffer *w = (struct sf_ring_buffer *)w_->data;
  monitor_daemon_rotate_collect_flush(w);
  print_buffer_status(w);
}

void monitor_daemon_sample_timer_cb(struct ev_loop *loop, ev_timer *w_, int revents)
{
  (void)revents;
  static double last_sample_fire;
  double now_s = monitor_daemon_get_realtime_now();
  /* jobid: refreshed on ev_stat (JOBID file) and at startup; avoids fopen/fclose each tick. */
  struct sf_ring_buffer *w = (struct sf_ring_buffer *)w_->data;
  monitor_daemon_log_timer_drift("sample", now_s, sample_timer_period, &last_sample_fire);
  /* Fast ticks collect only fast-tier keys; every sample_freq_slow seconds a
   * full sample (fast + slow) is taken. When enable_slow_tier is off, phase
   * stays COLLECT_FULL (legacy single-tier behavior). */
  stats_runtime_collect_phase_for_tick(now_s, &monitor_daemon_last_slow_slot, sample_freq_slow);
#ifdef MONITOR_SHARED_NODE_MULTI_JID
  job_shared_emit_sample_burst(w);
  monitor_daemon_spill_ram_window(w);
#else
  /* A self-rotation re-plan asked for a header (new banner / schema G). */
  monitor_daemon_collect_to_ring(w, stats_format_take_header_request(), NULL);
#endif
  stats_spool_tick(g_spool);
  monitor_daemon_sample_served_at = now_s;
  monitor_daemon_reanchor_sample_timer(loop, sample_timer_period);
  print_buffer_status(w);
}

void monitor_daemon_send_timer_cb(struct ev_loop *loop, ev_timer *w_, int revents)
{
  (void)loop;
  (void)revents;
  static double last_send_fire;
  double now_s = monitor_daemon_get_realtime_now();
  struct sf_ring_buffer *w = (struct sf_ring_buffer *)w_->data;
  monitor_daemon_log_timer_drift("send", now_s, send_freq, &last_send_fire);
  monitor_daemon_resend_ring_buffer_if_nonempty(w);
  print_buffer_status(w);
}

static void monitor_daemon_fd_apply_jobid_change(struct sf_ring_buffer *w, const char *new_jobid)
{
  char *mark_line = NULL;
  int write_hdr = 0;

  if (w == NULL || new_jobid == NULL)
    return;
  if (strcmp(new_jobid, "-") != 0) {
    monitor_daemon_jobid_assign(jobid, sizeof jobid, new_jobid);
    monitor_log_info("Loading jobid %s from %s\n", jobid, jobid_file_path);
    sample_timer_period = sample_freq;
    mark_line = strf("begin %s", jobid);
  } else {
    monitor_log_info("Unloading jobid %s from %s\n", jobid, jobid_file_path);
    mark_line = strf("end %s", jobid);
    /*
     * Idle (`-`) must keep the same sampling cadence as a cold start with no job.
     * Historic code used 3600s here; that left q_count at 0 for up to an hour while send_timer
     * still ran, so archives looked "stalled" and broker traffic was only from other hosts.
     */
    sample_timer_period = sample_freq;
    write_hdr = 1;
  }
  monitor_daemon_reanchor_sample_timer(EV_DEFAULT, sample_timer_period);
  monitor_daemon_collect_to_ring(w, write_hdr, mark_line);
  free(mark_line);
}

void monitor_daemon_fd_cb(struct ev_loop *loop, ev_stat *w_, int revents)
{
  char new_jobid[80];

  (void)loop;
  (void)revents;
  if (w_ == NULL)
    return;
  struct sf_ring_buffer *w = (struct sf_ring_buffer *)w_->data;

  monitor_daemon_jobid_assign(new_jobid, sizeof new_jobid, "-");
  if (jobid_file_path != NULL)
    pscanf(jobid_file_path, "%79s", new_jobid);

  if (strcmp(jobid, new_jobid) != 0) {
    monitor_daemon_fd_apply_jobid_change(w, new_jobid);
    monitor_daemon_jobid_assign(jobid, sizeof jobid, new_jobid);
  }
  print_buffer_status(w);
}

void monitor_daemon_signal_cb_int(struct ev_loop *loop, ev_signal *sig, int revents)
{
  (void)revents;
  struct sf_ring_buffer *w = (struct sf_ring_buffer *)sig->data;
  monitor_daemon_resend_ring_buffer_if_nonempty(w);
  print_buffer_status(w);
  monitor_daemon_spool_close(w);
  stats_buffer_rmq_shutdown();
  stats_runtime_daemon_reset_types();
  monitor_log_info("Stopping hpcperfstatsd\n");
  if (pid_fd != -1) {
    if (lockf(pid_fd, F_ULOCK, 0) != 0)
      monitor_log_warn("Failed unlocking pid file fd=%d: %m\n", pid_fd);
    close(pid_fd);
  }
  if (pid_file_name != NULL)
    unlink(pid_file_name);
  ev_break(loop, EVBREAK_ALL);
}

void monitor_daemon_signal_cb_hup(struct ev_loop *loop, ev_signal *sig, int revents)
{
  (void)loop;
  (void)revents;
  struct sf_ring_buffer *w = (struct sf_ring_buffer *)sig->data;
  monitor_log_info("Reloading hpcperfstatsd config file %s\n", conf_file_name);
  monitor_daemon_last_slow_slot = -1;
  stats_runtime_daemon_reset_types();
  stats_buffer_runtime_caches_reset();
  hwdetect_invalidate_probe_cache();
  read_conf_file();
#ifndef MONITOR_SHARED_NODE_MULTI_JID
  monitor_jobid_watch_arm(loop, jobid_file_path, w);
#endif
  if (stats_runtime_daemon_ensure_types() < 0)
    monitor_log_warn("Failed preparing daemon stats runtime after SIGHUP\n");
  monitor_daemon_spool_open_or_reload();
  monitor_daemon_resend_ring_buffer_if_nonempty(w);
  sample_timer_period = sample_freq;
  send_timer.repeat = send_freq;
  monitor_daemon_reanchor_sample_timer(EV_DEFAULT, sample_timer_period);
  ev_timer_again(EV_DEFAULT, &send_timer);
  monitor_log_info("Setting hpcperfstatsd sample frequency to %.1fs\n", sample_freq);
  monitor_log_info("Setting hpcperfstatsd send frequency to %.1fs\n", send_freq);
  monitor_log_info("Setting hpcperfstatsd buffer capacity to %d samples (%.2fh)\n", max_buffer_size,
                   buffer_hours);
  /*
   * Match daemon startup: emit `$`/schema refresh after reload so archives see updated types
   * without waiting for the periodic rotate timer.
   */
  monitor_daemon_rotate_collect_flush(w);
  print_buffer_status(w);
}

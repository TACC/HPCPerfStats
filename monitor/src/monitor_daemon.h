/*
 * Internal to the hpcperfstatsd daemon: shared between monitor.c (main, ev setup)
 * and monitor_daemon.c. Not an installable/public API.
 */
#ifndef MONITOR_DAEMON_H
#define MONITOR_DAEMON_H

#include <stdio.h>
#include <ev.h>
#include "cpu_counter_mode.h"
#include "perf_util_contention.h"
#include "stats_buffer.h"

/* Periodic `$`/schema rotation interval (seconds); shared by daemon init and libev rotate_timer. */
#define MONITOR_DAEMON_SCHEMA_ROTATE_SEC (6 * 3600)

extern char *app_name;
extern char *conf_file_name;
extern FILE *log_stream;
extern char *server;
extern char *queue;
extern char *port;
extern char *rmq_user;
extern char *rmq_password;
extern char *dumpfile_dir;
extern char *jobid_file_path;
extern double sample_freq;
extern double sample_freq_slow;
extern double send_freq;
extern double buffer_hours;
/* Seconds a published message may wait for the broker's ack (conf rmq_confirm_timeout). */
extern double rmq_confirm_timeout;
extern int enable_slow_tier;
extern enum cpu_counter_mode cpu_counter_mode;
/* PMU contention conf keys (perf_util_contention.h defaults): window in collects, threshold as a
 * fraction of solo, explicit hold in seconds (0 = no line) and the hold in force after
 * monitor_daemon_finalize_runtime_settings (at least sample_freq_slow). */
extern int pmu_contention_window;
extern double pmu_contention_threshold;
extern double pmu_contention_hold;
extern double pmu_contention_hold_effective;
extern char *collection_profile;
extern char *disable_types;
extern char *intel_gpu_backend;
extern int max_buffer_size;
extern int allow_ring_buffer_overwrite;
extern ev_timer sample_timer;
extern ev_timer send_timer;
extern ev_timer rotate_timer;
extern ev_timer hourly_status_timer;

int read_conf_file(void);
void monitor_daemon_conf_set_buffer_max(int value);
void monitor_daemon_finalize_runtime_settings(void);
/* Open the disk spool under dumpfile_dir with record cap max_buffer_size (legacy dumpfiles are
 * adopted); on reload, reopen it only when either changed. Files and cursor are kept. */
void monitor_daemon_spool_open_or_reload(void);
/* Shutdown: append the RAM ring to the spool, then sync and close it. */
void monitor_daemon_spool_close(struct sf_ring_buffer *w);
void monitor_daemon_reanchor_sample_timer(struct ev_loop *loop, double period);
void monitor_daemon_rotate_collect_flush(struct sf_ring_buffer *w);
struct stats_buffer *monitor_daemon_alloc_stats_buffer(void);
/* Ring insert cap, STATS_SPOOL_RAM_FALLBACK_SEC of samples and always above the RAM window, so it
 * binds only while the spool cannot be written. */
int monitor_daemon_ram_cap(void);

void monitor_daemon_rotate_timer_cb(struct ev_loop *loop, ev_timer *w_, int revents);
void monitor_daemon_sample_timer_cb(struct ev_loop *loop, ev_timer *w_, int revents);
void monitor_daemon_send_timer_cb(struct ev_loop *loop, ev_timer *w_, int revents);
void monitor_daemon_hourly_status_cb(struct ev_loop *loop, ev_timer *w_, int revents);
void monitor_daemon_fd_cb(struct ev_loop *loop, ev_stat *w_, int revents);
void monitor_daemon_signal_cb_int(struct ev_loop *loop, ev_signal *sig, int revents);
void monitor_daemon_signal_cb_hup(struct ev_loop *loop, ev_signal *sig, int revents);

#endif

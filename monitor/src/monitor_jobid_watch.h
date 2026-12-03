/*
 * libev stat watcher on the scheduler jobid file (single-jid builds only; the
 * shared-node multi-jid build discovers jids from /proc and has no watcher).
 * Fires monitor_daemon_fd_cb with w->data set to the caller's data pointer.
 */
#ifndef MONITOR_JOBID_WATCH_H
#define MONITOR_JOBID_WATCH_H

#include <ev.h>

/*
 * (Re)arm the watcher on path. Stops any previous watch and frees its path copy,
 * then watches a private strdup of path, so the caller may free or reuse path
 * (read_conf_file replaces jobid_file_path on SIGHUP). A NULL path or a failed
 * strdup leaves the watcher stopped and logs one warning.
 */
void monitor_jobid_watch_arm(struct ev_loop *loop, const char *path, void *data);

#endif

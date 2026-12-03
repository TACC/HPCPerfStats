/* Jobid-file ev_stat watcher that owns its path string across SIGHUP reloads. */
#include <stdlib.h>
#include <string.h>

#include "monitor_daemon.h"
#include "monitor_jobid_watch.h"
#include "monitor_log.h"

/* ev_stat polling interval when the kernel cannot inotify the path (seconds). */
#define MONITOR_JOBID_WATCH_POLL_SEC 1.0

static ev_stat jobid_watcher;
static struct ev_loop *jobid_watch_loop;
static char *jobid_watch_path;

void monitor_jobid_watch_arm(struct ev_loop *loop, const char *path, void *data)
{
  if (jobid_watch_loop != NULL)
    ev_stat_stop(jobid_watch_loop, &jobid_watcher);
  jobid_watch_loop = NULL;
  free(jobid_watch_path);
  jobid_watch_path = path != NULL ? strdup(path) : NULL;
  if (jobid_watch_path == NULL) {
    monitor_log_warn("jobid file watcher stopped: %s\n",
                     path == NULL ? "no jobid file configured" : "out of memory copying path");
    return;
  }
  ev_stat_init(&jobid_watcher, monitor_daemon_fd_cb, jobid_watch_path,
               MONITOR_JOBID_WATCH_POLL_SEC);
  jobid_watcher.data = data;
  ev_stat_start(loop, &jobid_watcher);
  jobid_watch_loop = loop;
}

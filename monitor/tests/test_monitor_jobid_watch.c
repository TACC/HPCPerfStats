/*
 * The jobid watcher keeps a private copy of its path, so
 * read_conf_file freeing or reusing jobid_file_path on SIGHUP cannot leave the
 * watcher on a dangling or foreign path; a NULL path stops the watcher.
 */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <ev.h>

#include "monitor_daemon.h"
#include "monitor_jobid_watch.h"

/* Upper bound for one wait; covers the polling fallback used when inotify is unavailable. */
#define WAIT_FIRE_SEC 5.0
/* Longer than the polling interval, so a still-armed watcher would have fired. */
#define WAIT_QUIET_SEC 1.5

static int cb_calls;
static char cb_path[512];
static void *cb_data;
static int cb_file_exists;

void monitor_daemon_fd_cb(struct ev_loop *loop, ev_stat *w_, int revents)
{
  (void)revents;
  cb_calls++;
  snprintf(cb_path, sizeof cb_path, "%s", w_->path);
  cb_data = w_->data;
  cb_file_exists = w_->attr.st_nlink > 0;
  ev_break(loop, EVBREAK_ONE);
}

static void timeout_cb(struct ev_loop *loop, ev_timer *w, int revents)
{
  (void)w;
  (void)revents;
  ev_break(loop, EVBREAK_ONE);
}

static void reset_cb_record(void)
{
  cb_calls = 0;
  cb_path[0] = '\0';
  cb_data = NULL;
  cb_file_exists = 0;
}

static void write_file(const char *path, const char *text)
{
  FILE *f = fopen(path, "w");
  assert(f != NULL);
  assert(fputs(text, f) >= 0);
  assert(fclose(f) == 0);
}

/* Run the loop until the watcher fires or timeout_sec passes. */
static void run_until_cb(struct ev_loop *loop, double timeout_sec)
{
  ev_timer guard;
  ev_timer_init(&guard, timeout_cb, timeout_sec, 0.0);
  ev_timer_start(loop, &guard);
  ev_run(loop, 0);
  ev_timer_stop(loop, &guard);
}

static void make_paths(char *dir, size_t dir_sz, char *a, char *b, size_t path_sz)
{
  const char *tmp = getenv("TMPDIR");
  snprintf(dir, dir_sz, "%s/jobid_watch_XXXXXX", tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp");
  assert(mkdtemp(dir) != NULL);
  assert((size_t)snprintf(a, path_sz, "%s/jobid_a", dir) < path_sz);
  assert((size_t)snprintf(b, path_sz, "%s/jobid_b", dir) < path_sz);
  write_file(a, "-\n");
  write_file(b, "-\n");
}

static void test_rearm_keeps_private_path_copy(struct ev_loop *loop, const char *a, const char *b)
{
  int tag1 = 1;
  int tag2 = 2;
  char *conf_path = strdup(a);
  assert(conf_path != NULL);

  monitor_jobid_watch_arm(loop, conf_path, &tag1);
  /* The caller reuses and then frees its string, as read_conf_file does on reload. */
  memcpy(conf_path, b, strlen(b) + 1);
  reset_cb_record();
  write_file(a, "12345\n");
  run_until_cb(loop, WAIT_FIRE_SEC);
  free(conf_path);
  assert(cb_calls == 1);
  assert(strcmp(cb_path, a) == 0);
  assert(cb_data == &tag1);
  assert(cb_file_exists);

  conf_path = strdup(b);
  assert(conf_path != NULL);
  monitor_jobid_watch_arm(loop, conf_path, &tag2);
  free(conf_path);
  reset_cb_record();
  write_file(b, "67890123\n");
  run_until_cb(loop, WAIT_FIRE_SEC);
  assert(cb_calls == 1);
  assert(strcmp(cb_path, b) == 0);
  assert(cb_data == &tag2);
  assert(cb_file_exists);

  /* The old path is no longer watched. */
  reset_cb_record();
  write_file(a, "1\n");
  run_until_cb(loop, WAIT_QUIET_SEC);
  assert(cb_calls == 0);
}

static void test_null_path_stops_watcher(struct ev_loop *loop, const char *a)
{
  int tag = 3;
  monitor_jobid_watch_arm(loop, a, &tag);
  monitor_jobid_watch_arm(loop, NULL, &tag);
  reset_cb_record();
  write_file(a, "777777777\n");
  run_until_cb(loop, WAIT_QUIET_SEC);
  assert(cb_calls == 0);
  /* Stopping an already stopped watcher is harmless. */
  monitor_jobid_watch_arm(loop, NULL, NULL);
}

int main(void)
{
  char dir[256];
  char a[300];
  char b[300];
  struct ev_loop *loop = ev_loop_new(EVFLAG_AUTO);
  assert(loop != NULL);
  make_paths(dir, sizeof dir, a, b, sizeof a);

  test_rearm_keeps_private_path_copy(loop, a, b);
  test_null_path_stops_watcher(loop, a);

  assert(unlink(a) == 0);
  assert(unlink(b) == 0);
  assert(rmdir(dir) == 0);
  ev_loop_destroy(loop);
  printf("test_monitor_jobid_watch: OK\n");
  return 0;
}

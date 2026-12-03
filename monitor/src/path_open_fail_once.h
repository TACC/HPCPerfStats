#ifndef PATH_OPEN_FAIL_ONCE_H
#define PATH_OPEN_FAIL_ONCE_H

#include <dirent.h>
#include <errno.h>
#include <stdio.h>

#include "fileio.h"

/* Paths whose open failed are skipped until the next path_open_fail_reset_skips(); each path
 * logs its first failure only. Per-pid /proc paths must not enter the list (pids churn). */
int path_open_is_skipped(const char *path);
/* Records a failed open of path (errno is the open's). Returns 1 when this call logged it. */
int path_open_record_failure_once(const char *path);
/* Record path as failed without logging (for non-open errors that should not repeat). Mark keys
 * stay skipped across resets. */
void path_fail_mark(const char *path);
/* Once per window (slow tick): un-skips every recorded path so it is tried again, and drops the
 * paths that did not fail again since the previous reset, bounding the list to one window. */
void path_open_fail_reset_skips(void);

static inline DIR *path_opendir_or_record_fail(const char *path)
{
  if (path_open_is_skipped(path)) {
    errno = ENOENT; /* same as path_read for a path that already failed to open */
    return NULL;
  }
  DIR *d = STATS_FAULT("opendir", path, &errno) ? NULL : opendir(path);
  if (d == NULL)
    path_open_record_failure_once(path);
  return d;
}

static inline FILE *path_file_fopen_read(const char *path)
{
  if (path_open_is_skipped(path))
    return NULL;
  FILE *f = file_fopen_read(path);
  if (f == NULL)
    path_open_record_failure_once(path);
  return f;
}

#endif

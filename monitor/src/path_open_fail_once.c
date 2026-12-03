#include <errno.h>
#include <stdlib.h>
#include <string.h>

#include "path_open_fail_once.h"
#include "trace.h"

struct failed_path {
  char *key;
  unsigned int skip : 1;   /* skip opens until the next reset */
  unsigned int logged : 1; /* first failure already logged */
  unsigned int mark : 1;   /* path_fail_mark key: skipped across resets */
  unsigned int failed : 1; /* failed since the previous reset */
};

static struct failed_path *failed;
static size_t failed_n;
static size_t failed_cap;

static struct failed_path *failed_find(const char *path)
{
  size_t i;

  for (i = 0; i < failed_n; i++)
    if (strcmp(failed[i].key, path) == 0)
      return &failed[i];
  return NULL;
}

/* Existing entry for path, else a new zeroed one; NULL when out of memory. */
static struct failed_path *failed_get(const char *path)
{
  struct failed_path *f = failed_find(path);
  char *k;

  if (f != NULL)
    return f;
  if (failed_n >= failed_cap) {
    size_t ncap = failed_cap ? failed_cap * 2 : 32u;
    struct failed_path *more = (struct failed_path *)realloc(failed, ncap * sizeof(*more));

    if (more == NULL)
      return NULL;
    failed = more;
    failed_cap = ncap;
  }
  k = strdup(path);
  if (k == NULL)
    return NULL;
  f = &failed[failed_n++];
  memset(f, 0, sizeof(*f));
  f->key = k;
  return f;
}

int path_open_is_skipped(const char *path)
{
  const struct failed_path *f = path != NULL ? failed_find(path) : NULL;

  return f != NULL && f->skip;
}

void path_fail_mark(const char *path)
{
  struct failed_path *f = path != NULL ? failed_get(path) : NULL;

  if (f != NULL)
    f->skip = f->mark = 1;
}

int path_open_record_failure_once(const char *path)
{
  int err = errno;
  struct failed_path *f;
  int log_now;

  if (path == NULL)
    return 0;
  f = failed_get(path);
  log_now = f == NULL || !f->logged; /* out of memory: log every failure, as untracked */
  if (f != NULL)
    f->skip = f->logged = f->failed = 1;
  if (log_now) {
    errno = err;
    /* Missing sysfs/proc trees (no Lustre, no IB, ...) are normal on many hosts. */
    if (err == ENOENT)
      TRACE("cannot open `%s': %m\n", path);
    else
      ERROR("cannot open `%s': %m\n", path);
  }
  errno = err;
  return log_now;
}

void path_open_fail_reset_skips(void)
{
  size_t i, kept = 0;

  for (i = 0; i < failed_n; i++) {
    struct failed_path f = failed[i];

    if (!f.mark && !f.failed) {
      free(f.key);
      continue;
    }
    f.skip = f.mark;
    f.failed = 0;
    failed[kept++] = f;
  }
  failed_n = kept;
}

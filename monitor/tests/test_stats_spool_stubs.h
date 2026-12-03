/* Recording syscall hooks for test_stats_spool: each hook logs its arguments, then makes the
 * real call so the spool files on disk stay genuine. */
#ifndef TEST_STATS_SPOOL_STUBS_H
#define TEST_STATS_SPOOL_STUBS_H

#include <time.h>

#include "stats_spool.h"

#define SPOOL_STUB_CALLS_MAX 1024

struct spool_stub_call {
  int fd;
  long long off;
  long long len;
  int arg; /* sync_file_range flags or posix_fadvise advice */
};

struct spool_stub_state {
  int n_writev;
  int n_sync;
  int n_fadvise;
  int n_fdatasync;
  struct spool_stub_call sync[SPOOL_STUB_CALLS_MAX];
  struct spool_stub_call fadvise[SPOOL_STUB_CALLS_MAX];
  time_t now;      /* monotonic seconds returned by the clock hook */
  int fault_errno; /* nonzero: the "spool_write" fault point fails with it */
};

extern struct spool_stub_state g_spool_stub;
extern const struct stats_spool_ops spool_stub_ops;

void spool_stub_reset(void);

#endif

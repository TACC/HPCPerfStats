/* perf_util_holders - bounded scan for processes that hold perf_event fds ("possible holders").
 *
 * Diagnostic only: run when the contention WARN is about to be logged, never per collect. A perf
 * fd is not a counter (a process can hold many fds and no counter), so the result names possible
 * holders. The scan stops at fixed caps (pids, fds per pid, time) and says when it was cut short. */
#ifndef PERF_UTIL_HOLDERS_H
#define PERF_UTIL_HOLDERS_H

#include <stddef.h>

#define PERF_HOLDERS_MAX_PIDS 4096        /* /proc entries examined */
#define PERF_HOLDERS_MAX_FDS_PER_PID 4096 /* fd entries examined per process */
#define PERF_HOLDERS_MAX_NS 20000000LL    /* wall budget of one scan (20 ms, monotonic) */
#define PERF_HOLDERS_TOP 3                /* processes named in the result */
#define PERF_HOLDERS_COMM_MAX 16          /* kernel TASK_COMM_LEN without the NUL */

/** Monotonic clock in ns; injectable for tests. */
typedef long long (*perf_holders_clock_fn)(void);

struct perf_holder {
  int pid;
  unsigned int fds; /* anon_inode:[perf_event] fds seen */
  char comm[PERF_HOLDERS_COMM_MAX + 1];
};

struct perf_holders {
  struct perf_holder top[PERF_HOLDERS_TOP]; /* by fd count, largest first */
  int n;
  int truncated; /* a pid, fd or time cap stopped the scan */
};

/**
 * Scans `<proc_root>/<pid>/fd/` for fds whose link target is `anon_inode:[perf_event]` and keeps
 * the PERF_HOLDERS_TOP processes with the most, skipping @p self_pid.
 * @param proc_root "/proc" in production; a fake tree in tests (NULL = "/proc").
 * @param clock_ns monotonic clock for the time cap (NULL = CLOCK_MONOTONIC).
 * @return 0, or -1 when @p out is NULL or proc_root cannot be opened (out->n 0).
 */
int perf_holders_scan(const char *proc_root, int self_pid, perf_holders_clock_fn clock_ns,
                      struct perf_holders *out);

/** "possible holders: perf (412 perf fds), ..." or "possible holders: none found", with
 * ", scan truncated" when a cap hit. @return snprintf's length. */
int perf_holders_format(const struct perf_holders *h, char *buf, size_t cap);

#endif

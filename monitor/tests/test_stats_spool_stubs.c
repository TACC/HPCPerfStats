/* Recording syscall hooks and the fault point used by test_stats_spool. */
#include "test_stats_spool_stubs.h"

#include <fcntl.h>
#include <string.h>
#include <unistd.h>

#include "stats_sentinel_debug.h"

struct spool_stub_state g_spool_stub;

void spool_stub_reset(void)
{
  memset(&g_spool_stub, 0, sizeof(g_spool_stub));
  g_spool_stub.now = 1000;
}

static void spool_stub_note(struct spool_stub_call *calls, int *n, int fd, long long off,
                            long long len, int arg)
{
  if (*n < SPOOL_STUB_CALLS_MAX)
    calls[*n] = (struct spool_stub_call){.fd = fd, .off = off, .len = len, .arg = arg};
  (*n)++;
}

static ssize_t spool_stub_writev(int fd, const struct iovec *iov, int iovcnt)
{
  g_spool_stub.n_writev++;
  return writev(fd, iov, iovcnt);
}

static int spool_stub_sync_file_range(int fd, off64_t off, off64_t len, unsigned int flags)
{
  spool_stub_note(g_spool_stub.sync, &g_spool_stub.n_sync, fd, (long long)off, (long long)len,
                  (int)flags);
  return sync_file_range(fd, off, len, flags);
}

static int spool_stub_fadvise(int fd, off_t off, off_t len, int advice)
{
  spool_stub_note(g_spool_stub.fadvise, &g_spool_stub.n_fadvise, fd, (long long)off, (long long)len,
                  advice);
  return posix_fadvise(fd, off, len, advice);
}

static int spool_stub_fdatasync(int fd)
{
  g_spool_stub.n_fdatasync++;
  return fdatasync(fd);
}

static int spool_stub_clock(clockid_t clk, struct timespec *ts)
{
  (void)clk;
  ts->tv_sec = g_spool_stub.now;
  ts->tv_nsec = 0;
  return 0;
}

const struct stats_spool_ops spool_stub_ops = {
    .writev_fn = spool_stub_writev,
    .sync_file_range_fn = spool_stub_sync_file_range,
    .fadvise_fn = spool_stub_fadvise,
    .fdatasync_fn = spool_stub_fdatasync,
    .clock_fn = spool_stub_clock,
};

int stats_fault_forced(const char *point, const char *subject, int *err)
{
  (void)subject;
  if (g_spool_stub.fault_errno == 0 || strcmp(point, "spool_write") != 0)
    return 0;
  if (err != NULL)
    *err = g_spool_stub.fault_errno;
  return 1;
}

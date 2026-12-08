/* Bounded /proc scan for perf_event fd holders (see perf_util_holders.h). Portable C. */
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "perf_util_holders.h"

#define PERF_HOLDERS_LINK "anon_inode:[perf_event]"
/* fds read between two clock checks inside one process. */
#define PERF_HOLDERS_CLOCK_EVERY 64

static long long monotonic_ns(void)
{
  struct timespec ts;

  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
    return 0;
  return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

/* Decimal pid of a /proc entry name, or -1 for anything else. */
static int entry_pid(const char *name)
{
  char *end;
  long v;

  if (name[0] < '0' || name[0] > '9')
    return -1;
  v = strtol(name, &end, 10);
  return (*end == '\0' && v > 0 && v <= 0x7fffffffL) ? (int)v : -1;
}

/* perf_event fds of one process; sets *truncated when the fd or time cap stops it. */
static unsigned int count_perf_fds(const char *proc_root, int pid, perf_holders_clock_fn clock_ns,
                                   long long deadline, int *truncated)
{
  char dir[512], path[600], target[64];
  struct dirent *de;
  unsigned int seen = 0, perf = 0;
  DIR *d;

  if (snprintf(dir, sizeof(dir), "%s/%d/fd", proc_root, pid) >= (int)sizeof(dir) ||
      (d = opendir(dir)) == NULL)
    return 0; /* gone, or not ours to read */
  while ((de = readdir(d)) != NULL) {
    ssize_t n;

    if (de->d_name[0] == '.')
      continue;
    if (seen >= PERF_HOLDERS_MAX_FDS_PER_PID ||
        (seen % PERF_HOLDERS_CLOCK_EVERY == 0 && seen > 0 && clock_ns() >= deadline)) {
      *truncated = 1;
      break;
    }
    seen++;
    if (snprintf(path, sizeof(path), "%s/%s", dir, de->d_name) >= (int)sizeof(path))
      continue;
    n = readlink(path, target, sizeof(target) - 1);
    if (n <= 0)
      continue;
    target[n] = '\0';
    perf += strcmp(target, PERF_HOLDERS_LINK) == 0;
  }
  closedir(d);
  return perf;
}

/* `<proc_root>/<pid>/comm` without its newline; "?" when unreadable. */
static void read_comm(const char *proc_root, int pid, char *out, size_t cap)
{
  char path[512];
  FILE *f;

  snprintf(out, cap, "?");
  if (snprintf(path, sizeof(path), "%s/%d/comm", proc_root, pid) >= (int)sizeof(path) ||
      (f = fopen(path, "re")) == NULL)
    return;
  if (fgets(out, (int)cap, f) == NULL)
    snprintf(out, cap, "?");
  fclose(f);
  out[strcspn(out, "\n")] = '\0';
}

/* Inserts {pid, fds} into the top list (largest first) when it ranks. */
static void rank(struct perf_holders *h, const char *proc_root, int pid, unsigned int fds)
{
  int i = h->n < PERF_HOLDERS_TOP ? h->n : PERF_HOLDERS_TOP - 1;

  if (h->n == PERF_HOLDERS_TOP && fds <= h->top[i].fds)
    return;
  while (i > 0 && h->top[i - 1].fds < fds) {
    h->top[i] = h->top[i - 1];
    i--;
  }
  h->top[i].pid = pid;
  h->top[i].fds = fds;
  read_comm(proc_root, pid, h->top[i].comm, sizeof(h->top[i].comm));
  if (h->n < PERF_HOLDERS_TOP)
    h->n++;
}

int perf_holders_scan(const char *proc_root, int self_pid, perf_holders_clock_fn clock_ns,
                      struct perf_holders *out)
{
  struct dirent *de;
  long long deadline;
  int pids = 0;
  DIR *d;

  if (out == NULL)
    return -1;
  memset(out, 0, sizeof(*out));
  if (proc_root == NULL)
    proc_root = "/proc";
  if (clock_ns == NULL)
    clock_ns = monotonic_ns;
  if ((d = opendir(proc_root)) == NULL)
    return -1;
  deadline = clock_ns() + PERF_HOLDERS_MAX_NS;
  while ((de = readdir(d)) != NULL) {
    int pid = entry_pid(de->d_name);
    unsigned int fds;

    if (pid < 0 || pid == self_pid)
      continue;
    if (pids >= PERF_HOLDERS_MAX_PIDS || clock_ns() >= deadline) {
      out->truncated = 1;
      break;
    }
    pids++;
    fds = count_perf_fds(proc_root, pid, clock_ns, deadline, &out->truncated);
    if (fds > 0)
      rank(out, proc_root, pid, fds);
  }
  closedir(d);
  return 0;
}

int perf_holders_format(const struct perf_holders *h, char *buf, size_t cap)
{
  size_t used;
  int i;

  if (buf == NULL || cap == 0)
    return -1;
  used = (size_t)snprintf(buf, cap, "possible holders:");
  for (i = 0; h != NULL && i < h->n && used < cap; i++)
    used += (size_t)snprintf(buf + used, cap - used, "%s %s (%u perf fds)", i > 0 ? "," : "",
                             h->top[i].comm, h->top[i].fds);
  if ((h == NULL || h->n == 0) && used < cap)
    used += (size_t)snprintf(buf + used, cap - used, " none found");
  if (h != NULL && h->truncated && used < cap)
    used += (size_t)snprintf(buf + used, cap - used, ", scan truncated");
  return (int)used;
}

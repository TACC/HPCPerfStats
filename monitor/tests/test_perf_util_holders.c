/* perf_util_holders: the bounded possible-holder scan on a fake /proc tree - own pid skipped,
 * top three by perf fd count, comm cut at 16 characters, each cap (pids, fds per pid, time on a
 * fake clock) sets the truncated flag, and the WARN text. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "perf_util_holders.h"
#include "test_fake_perf.h"

static char g_root[512];
static long long g_now;
static long long g_step; /* ns the fake clock advances per call */

static long long fake_clock(void)
{
  g_now += g_step;
  return g_now;
}

static void link_fd(int pid, int fd, const char *target)
{
  char path[700];

  snprintf(path, sizeof(path), "%d/fd", pid);
  fake_sysfs_mkdir(g_root, path);
  snprintf(path, sizeof(path), "%s/%d/fd/%d", g_root, pid, fd);
  assert(symlink(target, path) == 0);
}

static void add_proc(int pid, const char *comm, int perf_fds, int other_fds)
{
  char rel[64];
  int fd;

  snprintf(rel, sizeof(rel), "%d/comm", pid);
  fake_sysfs_write(g_root, rel, comm);
  snprintf(rel, sizeof(rel), "%d/fd", pid);
  fake_sysfs_mkdir(g_root, rel);
  for (fd = 0; fd < perf_fds; fd++)
    link_fd(pid, fd, "anon_inode:[perf_event]");
  for (fd = 0; fd < other_fds; fd++)
    link_fd(pid, 10000 + fd, fd % 2 ? "socket:[123]" : "/dev/null");
}

static void fresh(void)
{
  if (g_root[0] != '\0')
    fake_sysfs_rm(g_root);
  fake_sysfs_init(g_root, sizeof(g_root));
  g_now = 0;
  g_step = 1;
}

static void test_top_three_and_self_skipped(void)
{
  struct perf_holders h;
  char text[256];

  fresh();
  add_proc(101, "perf\n", 5, 3);
  add_proc(102, "nvidia-powerd\n", 9, 0);
  add_proc(103, "vnfs-collector\n", 2, 1);
  add_proc(104, "bash\n", 0, 4); /* no perf fd: not a holder */
  add_proc(105, "likwid-perfctr\n", 1, 0);
  add_proc(200, "self\n", 50, 0);
  fake_sysfs_write(g_root, "self/comm", "x\n"); /* non-numeric entries are skipped */
  assert(perf_holders_scan(g_root, 200, fake_clock, &h) == 0);
  assert(h.n == 3 && !h.truncated);
  assert(h.top[0].pid == 102 && h.top[0].fds == 9 && strcmp(h.top[0].comm, "nvidia-powerd") == 0);
  assert(h.top[1].pid == 101 && h.top[1].fds == 5 && strcmp(h.top[1].comm, "perf") == 0);
  assert(h.top[2].pid == 103 && h.top[2].fds == 2);
  perf_holders_format(&h, text, sizeof(text));
  assert(strcmp(text, "possible holders: nvidia-powerd (9 perf fds), perf (5 perf fds), "
                      "vnfs-collector (2 perf fds)") == 0);
}

static void test_comm_cut_and_unreadable(void)
{
  struct perf_holders h;
  char rel[64];
  int i;

  fresh();
  add_proc(7, "a-very-long-process-name-here\n", 1, 0);
  snprintf(rel, sizeof(rel), "%d/fd", 8);
  fake_sysfs_mkdir(g_root, rel);
  link_fd(8, 0, "anon_inode:[perf_event]"); /* no comm file */
  assert(perf_holders_scan(g_root, -1, fake_clock, &h) == 0);
  assert(h.n == 2);
  i = h.top[0].pid == 7 ? 0 : 1;
  assert(h.top[i].pid == 7 && strcmp(h.top[i].comm, "a-very-long-proc") == 0);
  assert(h.top[1 - i].pid == 8 && strcmp(h.top[1 - i].comm, "?") == 0);
}

static void test_none_found_and_missing_root(void)
{
  struct perf_holders h;
  char text[256], missing[600];

  fresh();
  add_proc(10, "bash\n", 0, 2);
  assert(perf_holders_scan(g_root, -1, fake_clock, &h) == 0);
  assert(h.n == 0 && !h.truncated);
  perf_holders_format(&h, text, sizeof(text));
  assert(strcmp(text, "possible holders: none found") == 0);
  snprintf(missing, sizeof(missing), "%s/nope", g_root);
  assert(perf_holders_scan(missing, -1, fake_clock, &h) == -1 && h.n == 0);
  assert(perf_holders_scan(g_root, -1, fake_clock, NULL) == -1);
  perf_holders_format(NULL, text, sizeof(text));
  assert(strcmp(text, "possible holders: none found") == 0);
}

/* Each cap stops the scan and the text says so. */
static void test_caps_truncate(void)
{
  struct perf_holders h;
  char text[256], rel[64];
  int pid;

  fresh(); /* fds per pid */
  add_proc(20, "perf\n", PERF_HOLDERS_MAX_FDS_PER_PID + 5, 0);
  assert(perf_holders_scan(g_root, -1, fake_clock, &h) == 0);
  assert(h.truncated && h.n == 1 && h.top[0].fds <= PERF_HOLDERS_MAX_FDS_PER_PID);
  perf_holders_format(&h, text, sizeof(text));
  assert(strstr(text, ", scan truncated") != NULL);

  fresh(); /* pids */
  for (pid = 1; pid <= PERF_HOLDERS_MAX_PIDS + 3; pid++) {
    snprintf(rel, sizeof(rel), "%d", pid);
    fake_sysfs_mkdir(g_root, rel);
  }
  assert(perf_holders_scan(g_root, -1, fake_clock, &h) == 0);
  assert(h.truncated && h.n == 0);
  perf_holders_format(&h, text, sizeof(text));
  assert(strcmp(text, "possible holders: none found, scan truncated") == 0);

  fresh(); /* time: every clock call costs 5 ms, so the 20 ms budget ends after a few pids */
  for (pid = 1; pid <= 10; pid++)
    add_proc(pid, "p\n", 1, 0);
  g_step = 5000000LL;
  assert(perf_holders_scan(g_root, -1, fake_clock, &h) == 0);
  assert(h.truncated && h.n < 10);
}

int main(void)
{
  test_top_three_and_self_skipped();
  test_comm_cut_and_unreadable();
  test_none_found_and_missing_root();
  test_caps_truncate();
  fake_sysfs_rm(g_root);
  printf("test_perf_util_holders passed\n");
  return 0;
}

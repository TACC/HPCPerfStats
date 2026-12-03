/* path_open_fail_once: skip / logged flags, the per-window reset that drops recovered paths, mark
 * keys, and host_proc keeping per-pid /proc/<pid>/status misses out of the list. Built with
 * -DDEBUG so the stats_fault_forced definition below fails every per-pid status open. */
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>

#include "path_open_fail_once.h"
#include "stats.h"

struct stats_type *const stats_type_table[] = {NULL};
const size_t stats_type_nr = 0;
extern struct stats_type proc_stats_type;

static int g_status_opens_failed;
static char g_status_path[64]; /* one per-pid status path whose open failed */

/* Fails every open of /proc/<pid>/status, as for a process that exits between scandir and open. */
int stats_fault_forced(const char *point, const char *subject, int *err)
{
  size_t n = subject != NULL ? strlen(subject) : 0;

  if (strcmp(point, "open") != 0 || n < 7 || strncmp(subject, "/proc/", 6) != 0 ||
      strcmp(subject + n - 7, "/status") != 0)
    return 0;
  g_status_opens_failed++;
  snprintf(g_status_path, sizeof(g_status_path), "%s", subject);
  *err = ENOENT;
  return 1;
}

static int record_enoent(const char *path)
{
  errno = ENOENT;
  return path_open_record_failure_once(path);
}

static void test_record_skips_and_logs_once(void)
{
  static const char p[] = "/proc/this_path_should_not_exist_hpcperfstats_test";

  assert(path_open_is_skipped(p) == 0);
  assert(record_enoent(p) == 1);
  assert(path_open_is_skipped(p) != 0);
  assert(record_enoent(p) == 0);
  path_open_fail_reset_skips();
  path_open_fail_reset_skips();
}

static void test_reset_retries_path(void)
{
  static const char p[] = "/sys/hpcperfstats_test/retry";

  assert(record_enoent(p) == 1);
  path_open_fail_reset_skips();
  assert(path_open_is_skipped(p) == 0);
  path_open_fail_reset_skips();
}

static void test_reset_drops_recovered_paths(void)
{
  static const char still[] = "/sys/hpcperfstats_test/still_failing";
  static const char gone[] = "/sys/hpcperfstats_test/recovered";

  assert(record_enoent(still) == 1);
  assert(record_enoent(gone) == 1);
  path_open_fail_reset_skips();
  /* Next window: only `still` fails again; `gone` opened fine (or was not tried). */
  assert(record_enoent(still) == 0);
  path_open_fail_reset_skips();
  assert(path_open_is_skipped(still) == 0 && path_open_is_skipped(gone) == 0);
  /* `still` is held (its latch stays); `gone` was dropped, so a new failure logs again. */
  assert(record_enoent(still) == 0);
  assert(record_enoent(gone) == 1);
  path_open_fail_reset_skips();
  path_open_fail_reset_skips();
}

static void test_mark_keys_survive_reset(void)
{
  path_fail_mark("silent-mark-key");
  assert(path_open_is_skipped("silent-mark-key") != 0);
  path_open_fail_reset_skips();
  path_open_fail_reset_skips();
  assert(path_open_is_skipped("silent-mark-key") != 0);
}

static void test_logged_latch_survives_reset(void)
{
  static const char p[] = "/sys/hpcperfstats_test/latched";

  assert(record_enoent(p) == 1);
  path_open_fail_reset_skips();
  assert(path_open_is_skipped(p) == 0);
  assert(record_enoent(p) == 0);
  path_open_fail_reset_skips();
  assert(record_enoent(p) == 0);
  assert(path_open_is_skipped(p) != 0);
}

static void test_null_path(void)
{
  assert(path_open_is_skipped(NULL) == 0);
  assert(path_open_record_failure_once(NULL) == 0);
  path_fail_mark(NULL);
}

static void test_proc_status_miss_not_recorded(void)
{
  assert(stats_type_init(&proc_stats_type) == 0);
  (*proc_stats_type.st_collect)(&proc_stats_type);
  stats_type_destroy(&proc_stats_type);
  if (g_status_opens_failed == 0) {
    printf("test_path_open_fail_once: host_proc opened no /proc/<pid>/status (emulated /proc), "
           "skipping the per-pid check\n");
    return;
  }
  /* Recorded, the path would be skipped and a second failure would not log. */
  assert(path_open_is_skipped(g_status_path) == 0);
  assert(record_enoent(g_status_path) == 1);
}

int main(void)
{
  test_record_skips_and_logs_once();
  test_reset_retries_path();
  test_reset_drops_recovered_paths();
  test_mark_keys_survive_reset();
  test_logged_latch_survives_reset();
  test_null_path();
  test_proc_status_miss_not_recorded();
  printf("test_path_open_fail_once passed\n");
  return 0;
}

#include <assert.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "monitor_log.h"

static void test_info_goes_to_the_log_stream(void)
{
  FILE *f = tmpfile();

  assert(f != NULL);
  monitor_log_set_stream(f);
  monitor_log_info("n=%d txt=%s\n", 7, "ok");

  rewind(f);
  char buf[128];
  size_t n = fread(buf, 1, sizeof(buf) - 1u, f);
  buf[n] = '\0';
  assert(strcmp(buf, "n=7 txt=ok\n") == 0);

  monitor_log_set_stream(NULL);
  assert(monitor_log_get_stream() == stderr);

  fclose(f);
}

/* Under systemd (Type=simple) stdout is the journal socket, which glibc buffers fully: c122-018
 * (GB200, debug RPM) never showed the passive "PMU counters shared" WARN in the journal within
 * pmu_contention's window + 2 collects, because it sat in the stdout buffer until later DEBUG
 * output filled it. A DEBUG WARN / ERROR must reach stdout's file descriptor when logged. */
static void test_debug_warn_and_error_reach_a_fully_buffered_stdout(void)
{
  int fds[2];
  char buf[256];
  ssize_t n;

  assert(pipe(fds) == 0);
  assert(dup2(fds[1], STDOUT_FILENO) == STDOUT_FILENO);
  assert(setvbuf(stdout, NULL, _IOFBF, BUFSIZ) == 0);
  assert(fcntl(fds[0], F_SETFL, O_NONBLOCK) == 0);

  monitor_log_warn("arm_core_perf: PMU counters shared on %d of %d CPUs\n", 144, 144);
  n = read(fds[0], buf, sizeof(buf) - 1u);
  assert(n > 0);
  buf[n] = '\0';
  assert(strcmp(buf, "arm_core_perf: PMU counters shared on 144 of 144 CPUs\n") == 0);

  monitor_log_error("open %s failed\n", "x");
  n = read(fds[0], buf, sizeof(buf) - 1u);
  assert(n > 0);
  buf[n] = '\0';
  assert(strcmp(buf, "open x failed\n") == 0);

  close(fds[0]);
  close(fds[1]);
}

int main(void)
{
  test_info_goes_to_the_log_stream();
  test_debug_warn_and_error_reach_a_fully_buffered_stdout();
  return 0;
}

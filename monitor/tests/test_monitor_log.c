#include <assert.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include "monitor_log.h"
#include "trace.h"

/* c318-006 verify_full.log:102 glued a DEBUG TRACE line and an INFO line into one journal line:
 * stdout (TRACE, monitor_log_debug) was block-buffered while INFO went to unbuffered stderr, so
 * a buffer flush cut the TRACE line before the INFO write. After the startup call, a debug line
 * and the INFO line after it reach the shared journal pipe as two lines in order. The child
 * leaves with _exit, so anything still sitting in stdout's buffer is lost, as in the journal. */
static void test_startup_line_buffers_debug_stdout_before_info(void)
{
  int fds[2];
  char buf[512];
  ssize_t n;
  size_t len = 0;
  int status;
  pid_t pid;

  fflush(stdout);
  assert(pipe(fds) == 0);
  pid = fork();
  assert(pid >= 0);
  if (pid == 0) {
    close(fds[0]);
    dup2(fds[1], STDOUT_FILENO);
    dup2(fds[1], STDERR_FILENO);
    close(fds[1]);
    monitor_log_line_buffer_stdout();
    TRACE("host_cpu_hw %d fp_ops_retired\n", 93);
    monitor_log_debug("debug %s\n", "line");
    monitor_log_set_stream(stderr);
    monitor_log_info("x86_core_perf: PMU counters free again\n");
    _exit(0);
  }
  close(fds[1]);
  while (len < sizeof(buf) - 1u && (n = read(fds[0], buf + len, sizeof(buf) - 1u - len)) > 0)
    len += (size_t)n;
  buf[len] = '\0';
  close(fds[0]);
  assert(waitpid(pid, &status, 0) == pid);
  assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
  /* "<func>:<line>: host_cpu_hw ...\ndebug line\n<info>\n" and nothing else. */
  const char *want = ": host_cpu_hw 93 fp_ops_retired\ndebug line\n"
                     "x86_core_perf: PMU counters free again\n";
  const char *tail = strstr(buf, want);
  assert(strncmp(buf, __func__, strlen(__func__)) == 0);
  assert(tail != NULL && strcmp(tail, want) == 0);
  assert(memchr(buf, '\n', (size_t)(tail - buf)) == NULL);
}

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
  test_startup_line_buffers_debug_stdout_before_info();
  test_info_goes_to_the_log_stream();
  test_debug_warn_and_error_reach_a_fully_buffered_stdout();
  return 0;
}

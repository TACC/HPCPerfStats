/* monitor_options_apply_daemon_conf_kv: NULL, unknown and empty-value paths, the
 * cpu_counter_mode key and the retired emit_value_sentinels key. Log calls are recorded. */
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include <ev.h>

#include "daemonize.h"
#include "monitor_cli.h"
#include "monitor_daemon.h"
#include "monitor_log.h"
#include "monitor_options.h"

int pid_fd;
char *pid_file_name = NULL;
char *app_name = (char *)"test_monitor_options_kv";
char *conf_file_name = (char *)"/tmp/test.conf";
char *server = NULL;
char *queue = (char *)monitor_cli_lit_queue;
char *port = (char *)monitor_cli_lit_port;
char *rmq_user = (char *)monitor_cli_lit_rmq_user;
char *rmq_password = (char *)monitor_cli_lit_rmq_password;
char *dumpfile_dir = (char *)monitor_cli_lit_dumpfile_dir;
char *jobid_file_path = (char *)monitor_cli_lit_jobid_file_path;
double sample_freq = 30;
double sample_freq_slow = 600;
double send_freq = 300;
double buffer_hours = 6.0;
int enable_slow_tier = 1;
enum cpu_counter_mode cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
char *collection_profile = NULL;
char *disable_types = NULL;
char *intel_gpu_backend = NULL;
int max_buffer_size = 0;
ev_timer sample_timer;
ev_timer send_timer;
ev_timer rotate_timer;
ev_timer hourly_status_timer;

void monitor_daemon_conf_set_buffer_max(int value)
{
  max_buffer_size = value;
}

static unsigned g_infos;
static unsigned g_warns;
static char g_last_log[512];

static void record_log(unsigned *count, const char *fmt, va_list ap)
{
  (*count)++;
  vsnprintf(g_last_log, sizeof(g_last_log), fmt, ap);
}

void monitor_log_info(const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  record_log(&g_infos, fmt, ap);
  va_end(ap);
}

void monitor_log_warn(const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  record_log(&g_warns, fmt, ap);
  va_end(ap);
}

void monitor_log_error(const char *fmt, ...)
{
  (void)fmt;
  assert(0);
}

#ifdef DEBUG
void monitor_log_debug(const char *fmt, ...)
{
  (void)fmt;
}
#endif

static void reset_defaults(void)
{
  if (queue != NULL && queue != (char *)monitor_cli_lit_queue)
    free(queue);
  if (port != NULL && port != (char *)monitor_cli_lit_port)
    free(port);
  queue = (char *)monitor_cli_lit_queue;
  port = (char *)monitor_cli_lit_port;
  max_buffer_size = 0;
  enable_slow_tier = 1;
  sample_freq = 30;
  cpu_counter_mode = CPU_COUNTER_MODE_AUTO;
  g_infos = 0;
  g_warns = 0;
  g_last_log[0] = '\0';
}

static void test_null_key_or_value_is_noop(void)
{
  const char *port_before = port;

  reset_defaults();
  monitor_options_apply_daemon_conf_kv(NULL, "5672");
  monitor_options_apply_daemon_conf_kv("port", NULL);
  assert(port == port_before);
}

static void test_unknown_key_is_noop(void)
{
  const char *port_before = port;

  reset_defaults();
  monitor_options_apply_daemon_conf_kv("not_a_real_key", "value");
  assert(port == port_before);
  assert(max_buffer_size == 0);
}

static void test_trimmed_key_values_apply(void)
{
  reset_defaults();
  monitor_options_apply_daemon_conf_kv("port", "9999");
  assert(port != NULL);
  assert(strcmp(port, "9999") == 0);

  reset_defaults();
  monitor_options_apply_daemon_conf_kv("buffer", "2048");
  assert(max_buffer_size == 2048);
}

static void test_empty_value_lines(void)
{
  reset_defaults();
  monitor_options_apply_daemon_conf_kv("enable_slow_tier", "");
  assert(enable_slow_tier == 0);

  reset_defaults();
  monitor_options_apply_daemon_conf_kv("sample_freq", "");
  assert(sample_freq == 30);
}

/* Exact lowercase auto | fit | full; anything else (case, trailing text, empty) is one warn
 * and auto. */
static void test_cpu_counter_mode_values(void)
{
  static const char *const invalid[] = {"FULL", "fit # x", "fit full", "garbage", "", "fitt"};

  reset_defaults();
  monitor_options_apply_daemon_conf_kv("cpu_counter_mode", "fit");
  assert(cpu_counter_mode == CPU_COUNTER_MODE_FIT);
  monitor_options_apply_daemon_conf_kv("cpu_counter_mode", "full");
  assert(cpu_counter_mode == CPU_COUNTER_MODE_FULL);
  monitor_options_apply_daemon_conf_kv("cpu_counter_mode", "auto");
  assert(cpu_counter_mode == CPU_COUNTER_MODE_AUTO);
  assert(g_warns == 0);

  for (size_t i = 0; i < sizeof invalid / sizeof invalid[0]; i++) {
    reset_defaults();
    cpu_counter_mode = CPU_COUNTER_MODE_FULL;
    monitor_options_apply_daemon_conf_kv("cpu_counter_mode", invalid[i]);
    assert(cpu_counter_mode == CPU_COUNTER_MODE_AUTO);
    assert(g_warns == 1 && g_infos == 0);
    assert(strstr(g_last_log, "cpu_counter_mode") != NULL);
    assert(strstr(g_last_log, "auto") != NULL);
  }
}

/* The retired key only logs: at most one info (non-zero value) and one WARN (value 0) per
 * process. Each case runs in a child so the per-process latches start clear. */
static void run_in_child(void (*fn)(void))
{
  int status = 0;
  pid_t pid = fork();

  assert(pid >= 0);
  if (pid == 0) {
    fn();
    _exit(0);
  }
  assert(waitpid(pid, &status, 0) == pid);
  assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

static void legacy_sentinels_on_logs_one_info(void)
{
  reset_defaults();
  monitor_options_apply_daemon_conf_kv("emit_value_sentinels", "1");
  assert(g_infos == 1 && g_warns == 0);
  assert(strstr(g_last_log, "emit_value_sentinels") != NULL);
  monitor_options_apply_daemon_conf_kv("emit_value_sentinels", "1");
  assert(g_infos == 1 && g_warns == 0);
  monitor_options_apply_daemon_conf_kv("emit_value_sentinels", "0");
  monitor_options_apply_daemon_conf_kv("emit_value_sentinels", "0");
  assert(g_infos == 1 && g_warns == 1);
  assert(cpu_counter_mode == CPU_COUNTER_MODE_AUTO);
}

static void legacy_sentinels_off_logs_one_warn(void)
{
  reset_defaults();
  monitor_options_apply_daemon_conf_kv("emit_value_sentinels", "0");
  assert(g_warns == 1 && g_infos == 0);
  assert(strstr(g_last_log, "emit_value_sentinels 0") != NULL);
  assert(strstr(g_last_log, "always on") != NULL);
  monitor_options_apply_daemon_conf_kv("emit_value_sentinels", "0");
  assert(g_warns == 1 && g_infos == 0);
}

int main(void)
{
  test_null_key_or_value_is_noop();
  test_unknown_key_is_noop();
  test_trimmed_key_values_apply();
  test_empty_value_lines();
  test_cpu_counter_mode_values();
  run_in_child(legacy_sentinels_on_logs_one_info);
  run_in_child(legacy_sentinels_off_logs_one_warn);
  printf("test_monitor_options_kv passed\n");
  return 0;
}

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include "monitor_cli.h"
#include "monitor_daemon.h"
#include "monitor_options.h"

extern void test_monitor_cli_reset_globals(void);

static void next_cli_test(void)
{
  test_monitor_cli_reset_globals();
  optind = 1;
}

static void test_dumpfile_default_literal(void)
{
  assert(strcmp(monitor_cli_lit_dumpfile_dir, "/var/lib/hpcperfstats/dump") == 0);
}

static void test_heap_dup_from_default_literal(void)
{
  char *slot = (char *)monitor_cli_lit_queue;
  monitor_cli_heap_dup_setting(&slot, monitor_cli_lit_queue, "q2");
  assert(slot != (char *)monitor_cli_lit_queue);
  assert(strcmp(slot, "q2") == 0);
  free(slot);
}

static void test_heap_dup_replaces_heap_value(void)
{
  char *slot = strdup("old");
  assert(slot != NULL);
  monitor_cli_heap_dup_setting(&slot, monitor_cli_lit_queue, "new");
  assert(strcmp(slot, "new") == 0);
  free(slot);
}

static void test_parse_sets_server(void)
{
  next_cli_test();
  char *argv[] = {"prog", "-s", "rmq.example", NULL};
  int dm = -1;
  monitor_cli_parse_args(3, argv, &dm);
  assert(dm == 0);
  assert(server != NULL && strcmp(server, "rmq.example") == 0);
}

static void test_parse_double_config_replaces(void)
{
  next_cli_test();
  char *argv[] = {"prog", "-c", "/tmp/a", "-c", "/tmp/b", NULL};
  int dm;
  monitor_cli_parse_args(5, argv, &dm);
  assert(conf_file_name != NULL);
  assert(strcmp(conf_file_name, "/tmp/b") == 0);
}

static void test_parse_long_configfile_option(void)
{
  next_cli_test();
  char *argv[] = {"prog", "--configfile", "/etc/hpcperfstats.conf", NULL};
  int dm = 0;

  monitor_cli_parse_args(3, argv, &dm);
  assert(conf_file_name != NULL);
  assert(strcmp(conf_file_name, "/etc/hpcperfstats.conf") == 0);
}

static void test_parse_long_config_hyphen_option(void)
{
  next_cli_test();
  char *argv[] = {"prog", "--config-file", "/tmp/z.cfg", NULL};
  int dm = 0;

  monitor_cli_parse_args(3, argv, &dm);
  assert(conf_file_name != NULL);
  assert(strcmp(conf_file_name, "/tmp/z.cfg") == 0);
}

static void test_parse_daemon_flag(void)
{
  next_cli_test();
  char *argv[] = {"prog", "-d"};
  int dm = 0;
  monitor_cli_parse_args(2, argv, &dm);
  assert(dm == 1);
}

static void test_parse_collection_profile_option(void)
{
  next_cli_test();
  char *argv[] = {"prog", "--collection-profile", "minimal", NULL};
  int dm = 0;
  monitor_cli_parse_args(3, argv, &dm);
  assert(collection_profile != NULL);
  assert(strcmp(collection_profile, "minimal") == 0);
}

static void test_parse_disable_types_option(void)
{
  next_cli_test();
  char *argv[] = {"prog", "--disable-types", "host_proc,nvidia_gpu", NULL};
  int dm = 0;
  monitor_cli_parse_args(3, argv, &dm);
  assert(disable_types != NULL);
  assert(strcmp(disable_types, "host_proc,nvidia_gpu") == 0);
}

static void test_help_invokes_usage_and_exits_zero(void)
{
  pid_t pid = fork();
  assert(pid >= 0);
  if (pid == 0) {
    test_monitor_cli_reset_globals();
    optind = 1;
    char *argv[] = {"prog", "-h"};
    int dm = 0;
    monitor_cli_parse_args(2, argv, &dm);
    _exit(99);
  }
  int st;
  assert(waitpid(pid, &st, 0) == pid);
  assert(WIFEXITED(st) && WEXITSTATUS(st) == 0);
}

static void test_free_heap_resets_queue_to_default(void)
{
  next_cli_test();
  monitor_cli_heap_dup_setting(&jobid_file_path, monitor_cli_lit_jobid_file_path,
                               "/tmp/jobid_path");
  char *argv[] = {"prog", "-q", "myqueue"};
  int dm;
  monitor_cli_parse_args(3, argv, &dm);
  assert(queue != (char *)monitor_cli_lit_queue);
  assert(jobid_file_path != (char *)monitor_cli_lit_jobid_file_path);
  monitor_cli_free_heap();
  assert(queue == (char *)monitor_cli_lit_queue);
  assert(jobid_file_path == (char *)monitor_cli_lit_jobid_file_path);
  assert(server == NULL);
  assert(conf_file_name == NULL);
}

static void test_tier_defaults(void)
{
  next_cli_test();
  assert(sample_freq == 30);
  assert(sample_freq_slow == 600);
  assert(send_freq == 300);
  assert(enable_slow_tier == 1);
}

static void test_conf_sample_freq_slow(void)
{
  next_cli_test();
  monitor_options_apply_daemon_conf_kv("sample_freq_slow", "120");
  assert(sample_freq_slow == 120);
}

static void test_conf_enable_slow_tier(void)
{
  next_cli_test();
  monitor_options_apply_daemon_conf_kv("enable_slow_tier", "1");
  assert(enable_slow_tier == 1);
  monitor_options_apply_daemon_conf_kv("enable_slow_tier", "0");
  assert(enable_slow_tier == 0);
}

static void test_conf_cpu_counter_mode(void)
{
  next_cli_test();
  assert(cpu_counter_mode == CPU_COUNTER_MODE_AUTO);
  monitor_options_apply_daemon_conf_kv("cpu_counter_mode", "full");
  assert(cpu_counter_mode == CPU_COUNTER_MODE_FULL);
  monitor_options_apply_daemon_conf_kv("cpu_counter_mode", "Reduced");
  assert(cpu_counter_mode == CPU_COUNTER_MODE_AUTO);
  monitor_options_apply_daemon_conf_kv("cpu_counter_mode", "reduced");
  assert(cpu_counter_mode == CPU_COUNTER_MODE_REDUCED);
  monitor_options_apply_daemon_conf_kv("cpu_counter_mode", "fit"); /* legacy-fit */
  assert(cpu_counter_mode == CPU_COUNTER_MODE_REDUCED);
}

static void test_usage_contains_sentinel_strings(void)
{
  FILE *tmp = tmpfile();
  assert(tmp != NULL);
  monitor_options_print_daemon_usage(tmp);
  fflush(tmp);
  rewind(tmp);

  {
    char buf[8192];
    size_t n = fread(buf, 1, sizeof(buf) - 1, tmp);
    buf[n] = '\0';
    assert(strstr(buf, "Usage:") != NULL);
    assert(strstr(buf, "--sample-frequency") != NULL);
    assert(strstr(buf, "--send-frequency") != NULL);
    assert(strstr(buf, "--collection-profile") != NULL);
    assert(strstr(buf, "--disable-types") != NULL);
    assert(strstr(buf, "5672 is the default") != NULL);
  }
  fclose(tmp);
}

static void test_conf_freq_alias_maps_to_sample_freq(void)
{
  next_cli_test();
  monitor_options_apply_daemon_conf_kv("freq", "45");
  assert(sample_freq == 45);
  assert(sample_freq_slow == 600); /* alias must not touch the slow tier */
}

int main(void)
{
  test_dumpfile_default_literal();
  test_heap_dup_from_default_literal();
  test_heap_dup_replaces_heap_value();
  test_parse_sets_server();
  test_parse_double_config_replaces();
  test_parse_long_configfile_option();
  test_parse_long_config_hyphen_option();
  test_parse_daemon_flag();
  test_parse_collection_profile_option();
  test_parse_disable_types_option();
  test_help_invokes_usage_and_exits_zero();
  test_free_heap_resets_queue_to_default();
  test_tier_defaults();
  test_conf_sample_freq_slow();
  test_conf_enable_slow_tier();
  test_conf_cpu_counter_mode();
  test_usage_contains_sentinel_strings();
  test_conf_freq_alias_maps_to_sample_freq();
  test_monitor_cli_reset_globals();
  printf("test_monitor_cli passed\n");
  return 0;
}

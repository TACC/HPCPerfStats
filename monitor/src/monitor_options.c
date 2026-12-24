/* hpcperfstatsd getopt_long parsing and hpcperfstats.conf key dispatch. */
#include <errno.h>
#include <getopt.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "monitor_cli.h"
#include "monitor_daemon.h"
#include "monitor_log.h"
#include "monitor_options.h"
#include "stats_sentinel_debug.h"
#ifdef MONITOR_SHARED_NODE_MULTI_JID
#include "job_shared_emit.h"

int jid_require_step_id;
int jid_discover_pid_cap = 4096;
int affinity_pid_sample_limit = 8;
#endif

static int parse_double_arg(const char *raw, double *out)
{
  char *end = NULL;
  double v;

  if (raw == NULL || out == NULL || *raw == '\0')
    return -1;
  v = strtod(raw, &end);
  if (end == raw || *end != '\0' || !isfinite(v))
    return -1;
  *out = v;
  return 0;
}

/* cpu_counter_mode: auto | reduced | full; the renamed value fit logs one WARN per process and
 * runs reduced; anything else logs a WARN and uses auto. */
static void apply_cpu_counter_mode(const char *value)
{
  enum cpu_counter_mode mode = CPU_COUNTER_MODE_FULL;
  static int fit_warned;

  while (mode > CPU_COUNTER_MODE_AUTO && strcmp(value, cpu_counter_mode_name(mode)) != 0)
    mode--;
  if (strcmp(value, "fit") == 0) { /* legacy-fit */
    mode = CPU_COUNTER_MODE_REDUCED;
    if (!fit_warned) {
      fit_warned = 1;
      monitor_log_warn(
          "%s: cpu_counter_mode fit in file %s was renamed reduced; using " /* legacy-fit */
          "reduced\n",
          app_name, conf_file_name);
    }
  } else if (mode == CPU_COUNTER_MODE_AUTO && strcmp(value, "auto") != 0) {
    monitor_log_warn("%s: invalid cpu_counter_mode `%s` in file %s (auto, reduced or full); "
                     "using auto\n",
                     app_name, value, conf_file_name);
  }
  cpu_counter_mode = mode;
  monitor_log_debug("%s: Setting cpu_counter_mode to %s based on file %s\n", app_name,
                    cpu_counter_mode_name(mode), conf_file_name);
}

/* One WARN for an invalid pmu_contention_* value; @return @p dflt (the key takes its default,
 * never the previous value). */
static double warn_contention_default(const char *key, const char *value, const char *want,
                                      double dflt)
{
  monitor_log_warn("%s: invalid %s `%s` in file %s (%s); using the default\n", app_name, key, value,
                   conf_file_name, want);
  return dflt;
}

void monitor_options_pmu_contention_conf_reset(void)
{
  pmu_contention_window = PMU_CONTENTION_WINDOW_DEFAULT;
  pmu_contention_threshold = PMU_CONTENTION_THRESHOLD_DEFAULT;
  pmu_contention_hold = 0.0;
}

void monitor_options_print_daemon_usage(FILE *stream)
{
  if (stream == NULL)
    return;
  fprintf(
      stream,
      "Usage: %s [OPTION]... [TYPE]...\n"
      "Collect statistics.\n"
      "\n"
      "Mandatory arguments to long options are mandatory for short options too.\n"
      "  -h, --help         display this help and exit\n"
      "  -c [CONFIGFILE] or --configfile [CONFIGFILE] or --config-file [CONFIGFILE] Configuration "
      "file to use.\n"
      "  -s [SERVER]     or --server     [SERVER]     Server to send data.\n"
      "  -q [QUEUE]      or --queue      [QUEUE]      Queue to route data to on RMQ server. \n"
      "  -p [PORT]       or --port       [PORT]       Port to use (5672 is the default).\n"
      "  -t [TMP_DIR]    or --tmp        [TMP_DIR]    Disk spool directory for "
      "unsent samples (/var/lib/hpcperfstats/dump is the default).\n"
      "  -b [BUFFER]     or --buffer     [BUFFER]     Max samples kept in the disk "
      "spool (default: buffer_hours of samples).\n"
      "  -f [FREQUENCY]  or --frequency  [FREQUENCY]  Deprecated alias for --sample-frequency.\n"
      "     [SECONDS]    or --sample-frequency [SECONDS] Sampling cadence in seconds (default "
      "30).\n"
      "     [SECONDS]    or --send-frequency   [SECONDS] RabbitMQ send cadence in seconds (default "
      "300).\n"
      "     [PROFILE]    or --collection-profile [PROFILE] Type profile: default|minimal|full.\n"
      "     [CSV]        or --disable-types [CSV] Comma-separated stats types to disable.\n",
      program_invocation_short_name);
}

void monitor_options_parse_daemon_argv(int argc, char *argv[], int *daemonmode_out)
{
  struct option opts[] = {
      {"help", no_argument, 0, 'h'},
      {"daemon", no_argument, 0, 'd'},
      {"server", required_argument, 0, 's'},
      {"queue", required_argument, 0, 'q'},
      {"port", required_argument, 0, 'p'},
      {"buffer", required_argument, 0, 'b'},
      {"conf_file", required_argument, 0, 'c'},
      {"configfile", required_argument, 0, 'c'},
      {"config-file", required_argument, 0, 'c'},
      {"tmp_dir", required_argument, 0, 't'},
      {"frequency", required_argument, 0, 'f'},
      {"sample-frequency", required_argument, 0, 'F'},
      {"send-frequency", required_argument, 0, 'S'},
      {"collection-profile", required_argument, 0, 'P'},
      {"disable-types", required_argument, 0, 'T'},
      {NULL, 0, 0, 0},
  };

  if (daemonmode_out == NULL)
    return;
  *daemonmode_out = 0;

  for (;;) {
    int c = getopt_long(argc, argv, "hdc:s:q:f:F:S:P:T:p:b:t:", opts, NULL);

    if (c == -1)
      break;

    switch (c) {
    case 'd':
      *daemonmode_out = 1;
      break;
    case 's':
      free(server);
      server = strdup(optarg);
      break;
    case 'f':
      if (parse_double_arg(optarg, &sample_freq) != 0)
        monitor_log_warn("%s: ignoring invalid --frequency value `%s`\n", app_name, optarg);
      break;
    case 'F':
      if (parse_double_arg(optarg, &sample_freq) != 0)
        monitor_log_warn("%s: ignoring invalid --sample-frequency value `%s`\n", app_name, optarg);
      break;
    case 'S':
      if (parse_double_arg(optarg, &send_freq) != 0)
        monitor_log_warn("%s: ignoring invalid --send-frequency value `%s`\n", app_name, optarg);
      break;
    case 'P':
      free(collection_profile);
      collection_profile = strdup(optarg);
      break;
    case 'T':
      free(disable_types);
      disable_types = strdup(optarg);
      break;
    case 'c':
      free(conf_file_name);
      conf_file_name = strdup(optarg);
      break;
    case 'q':
      monitor_cli_heap_dup_setting(&queue, monitor_cli_lit_queue, optarg);
      break;
    case 'p':
      monitor_cli_heap_dup_setting(&port, monitor_cli_lit_port, optarg);
      break;
    case 't':
      monitor_cli_heap_dup_setting(&dumpfile_dir, monitor_cli_lit_dumpfile_dir, optarg);
      break;
    case 'b':
      max_buffer_size = atoi(optarg);
      break;
    case 'h':
      monitor_options_print_daemon_usage(stderr);
      exit(0);
    case '?':
      fprintf(stderr, "Try `%s --help' for more information.\n", program_invocation_short_name);
      exit(1);
    }
  }
}

void monitor_options_apply_daemon_conf_kv(const char *key, const char *value_line)
{
  if (key == NULL || value_line == NULL)
    return;

  if (strcmp(key, "server") == 0) {
    free(server);
    server = strdup(value_line);
    monitor_log_debug("%s: Setting server to %s based on file %s\n", app_name, server,
                      conf_file_name);
  }
  if (strcmp(key, "queue") == 0) {
    monitor_cli_heap_dup_setting(&queue, monitor_cli_lit_queue, value_line);
    monitor_log_debug("%s: Setting queue to %s based on file %s\n", app_name, queue,
                      conf_file_name);
  }
  if (strcmp(key, "port") == 0) {
    monitor_cli_heap_dup_setting(&port, monitor_cli_lit_port, value_line);
    monitor_log_debug("%s: Setting server port to %s based on file %s\n", app_name, port,
                      conf_file_name);
  }
  if (strcmp(key, "user") == 0) {
    monitor_cli_heap_dup_setting(&rmq_user, monitor_cli_lit_rmq_user, value_line);
    monitor_log_debug("%s: Setting RMQ user to %s based on file %s\n", app_name, rmq_user,
                      conf_file_name);
  }
  if (strcmp(key, "password") == 0) {
    monitor_cli_heap_dup_setting(&rmq_password, monitor_cli_lit_rmq_password, value_line);
    monitor_log_debug("%s: Setting RMQ password from file %s\n", app_name, conf_file_name);
  }
  if (strcmp(key, "buffer") == 0) {
    monitor_daemon_conf_set_buffer_max(atoi(value_line));
    monitor_log_debug("%s: Setting buffer size to %d based on file %s\n", app_name, max_buffer_size,
                      conf_file_name);
  }
  if (strcmp(key, "sample_freq") == 0) {
    if (parse_double_arg(value_line, &sample_freq) == 0)
      monitor_log_debug("%s: Setting sample frequency to %f based on file %s\n", app_name,
                        sample_freq, conf_file_name);
    else
      monitor_log_warn("%s: ignoring invalid sample_freq `%s` in file %s\n", app_name, value_line,
                       conf_file_name);
  }
  if (strcmp(key, "sample_freq_slow") == 0) {
    if (parse_double_arg(value_line, &sample_freq_slow) == 0)
      monitor_log_debug("%s: Setting slow sample frequency to %f based on file %s\n", app_name,
                        sample_freq_slow, conf_file_name);
    else
      monitor_log_warn("%s: ignoring invalid sample_freq_slow `%s` in file %s\n", app_name,
                       value_line, conf_file_name);
  }
  if (strcmp(key, "enable_slow_tier") == 0) {
    enable_slow_tier = (atoi(value_line) != 0) ? 1 : 0;
    monitor_log_debug("%s: Setting enable_slow_tier to %d based on file %s\n", app_name,
                      enable_slow_tier, conf_file_name);
  }
  if (strcmp(key, "cpu_counter_mode") == 0)
    apply_cpu_counter_mode(value_line);
  if (strcmp(key, "pmu_contention_window") == 0) {
    double v;

    pmu_contention_window = (parse_double_arg(value_line, &v) == 0 && v >= 1 &&
                             v <= PMU_CONTENTION_WINDOW_MAX && v == (double)(int)v)
                                ? (int)v
                                : warn_contention_default(key, value_line, "1-1000 collects",
                                                          PMU_CONTENTION_WINDOW_DEFAULT);
    monitor_log_debug("%s: Setting pmu_contention_window to %d based on file %s\n", app_name,
                      pmu_contention_window, conf_file_name);
  }
  if (strcmp(key, "pmu_contention_threshold") == 0) {
    double v;

    pmu_contention_threshold =
        (parse_double_arg(value_line, &v) == 0 && v > 0.0 && v <= 1.0)
            ? v
            : warn_contention_default(key, value_line, "a fraction above 0 and at most 1",
                                      PMU_CONTENTION_THRESHOLD_DEFAULT);
    monitor_log_debug("%s: Setting pmu_contention_threshold to %.2f based on file %s\n", app_name,
                      pmu_contention_threshold, conf_file_name);
  }
  if (strcmp(key, "pmu_contention_hold") == 0) {
    double v;

    /* 0 = no explicit hold: the effective hold is the default floor (finalize_runtime_settings). */
    pmu_contention_hold = (parse_double_arg(value_line, &v) == 0 && v > 0.0)
                              ? v
                              : warn_contention_default(key, value_line, "seconds above 0", 0.0);
    monitor_log_debug("%s: Setting pmu_contention_hold to %.0f based on file %s\n", app_name,
                      pmu_contention_hold, conf_file_name);
  }
  /* Value sentinels are always on, so the retired key only logs, once per kind per process. */
  if (strcmp(key, "emit_value_sentinels") == 0) {
    static int logged_info;
    static int logged_warn;
    int off = atoi(value_line) == 0;

    if (off && !logged_warn) {
      logged_warn = 1;
      monitor_log_warn("%s: emit_value_sentinels 0 in file %s is no longer supported: value "
                       "sentinels are always on (unread values print -<code>)\n",
                       app_name, conf_file_name);
    } else if (!off && !logged_info) {
      logged_info = 1;
      monitor_log_info("%s: emit_value_sentinels in file %s is retired and ignored (value "
                       "sentinels are always on); remove the line\n",
                       app_name, conf_file_name);
    }
  }
#ifdef DEBUG
  /* DEBUG only: release builds do not parse it. */
  if (strcmp(key, "debug_fault_inject") == 0) {
    if (stats_fault_inject_set == NULL || stats_fault_inject_set(value_line) < 0)
      monitor_log_warn("%s: ignoring malformed debug_fault_inject `%s` in file %s\n", app_name,
                       value_line, conf_file_name);
    else
      monitor_log_debug("%s: debug_fault_inject `%s` based on file %s\n", app_name, value_line,
                        conf_file_name);
  }
#endif
  if (strcmp(key, "send_freq") == 0) {
    if (parse_double_arg(value_line, &send_freq) == 0)
      monitor_log_debug("%s: Setting send frequency to %f based on file %s\n", app_name, send_freq,
                        conf_file_name);
    else
      monitor_log_warn("%s: ignoring invalid send_freq `%s` in file %s\n", app_name, value_line,
                       conf_file_name);
  }
  if (strcmp(key, "rmq_confirm_timeout") == 0) {
    double v;

    if (parse_double_arg(value_line, &v) == 0 && v > 0.0) {
      rmq_confirm_timeout = v;
      monitor_log_debug("%s: Setting rmq_confirm_timeout to %f based on file %s\n", app_name, v,
                        conf_file_name);
    } else {
      monitor_log_warn("%s: ignoring invalid rmq_confirm_timeout `%s` in file %s\n", app_name,
                       value_line, conf_file_name);
    }
  }
  if (strcmp(key, "buffer_hours") == 0) {
    if (sscanf(value_line, "%lf", &buffer_hours) == 1)
      monitor_log_debug("%s: Setting buffer hours to %f based on file %s\n", app_name, buffer_hours,
                        conf_file_name);
  }
  if (strcmp(key, "collection_profile") == 0) {
    free(collection_profile);
    collection_profile = strdup(value_line);
    monitor_log_debug("%s: Setting collection profile to %s based on file %s\n", app_name,
                      collection_profile, conf_file_name);
  }
  if (strcmp(key, "disable_types") == 0) {
    free(disable_types);
    disable_types = strdup(value_line);
    monitor_log_debug("%s: Setting disabled types to `%s` based on file %s\n", app_name,
                      disable_types, conf_file_name);
  }
  if (strcmp(key, "intel_gpu_backend") == 0) {
    free(intel_gpu_backend);
    intel_gpu_backend = strdup(value_line);
    monitor_log_debug("%s: Setting intel_gpu_backend to %s based on file %s\n", app_name,
                      intel_gpu_backend != NULL ? intel_gpu_backend : "(null)", conf_file_name);
  }
  if (strcmp(key, "freq") == 0) {
    if (parse_double_arg(value_line, &sample_freq) == 0)
      monitor_log_debug("%s: Deprecated key `freq` mapped to sample_freq=%f in file %s\n", app_name,
                        sample_freq, conf_file_name);
    else
      monitor_log_warn("%s: ignoring invalid deprecated freq `%s` in file %s\n", app_name,
                       value_line, conf_file_name);
  }
  if (strcmp(key, "jobid_file") == 0) {
    monitor_cli_heap_dup_setting(&jobid_file_path, monitor_cli_lit_jobid_file_path, value_line);
    monitor_log_debug("%s: Setting jobid file to %s based on file %s\n", app_name, jobid_file_path,
                      conf_file_name);
  }
#ifdef MONITOR_SHARED_NODE_MULTI_JID
  if (strcmp(key, "jid_require_step_id") == 0) {
    jid_require_step_id = (atoi(value_line) != 0) ? 1 : 0;
    monitor_log_debug("%s: Setting jid_require_step_id to %d based on file %s\n", app_name,
                      jid_require_step_id, conf_file_name);
  }
  if (strcmp(key, "jid_discover_pid_cap") == 0) {
    int v = atoi(value_line);

    if (v > 0)
      jid_discover_pid_cap = v;
    monitor_log_debug("%s: Setting jid_discover_pid_cap to %d based on file %s\n", app_name,
                      jid_discover_pid_cap, conf_file_name);
  }
  if (strcmp(key, "affinity_pid_sample_limit") == 0) {
    int v = atoi(value_line);

    if (v > 0)
      affinity_pid_sample_limit = v;
    monitor_log_debug("%s: Setting affinity_pid_sample_limit to %d based on file %s\n", app_name,
                      affinity_pid_sample_limit, conf_file_name);
  }
#endif
}

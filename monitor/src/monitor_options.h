/*
 * hpcperfstatsd command-line and configuration key handling.
 */
#ifndef MONITOR_OPTIONS_H
#define MONITOR_OPTIONS_H

#include <stdio.h>

void monitor_options_print_daemon_usage(FILE *stream);

/*! Parses hpcperfstatsd argv (CLI flags consumed via getopt_long). */
void monitor_options_parse_daemon_argv(int argc, char *argv[], int *daemonmode_out);

/*! Dispatch one trimmed daemon configuration assignment (`value_line` is the RHS). */
void monitor_options_apply_daemon_conf_kv(const char *key, const char *value_line);

/*! Returns pmu_contention_window / _threshold / _hold to their defaults (read_conf_file calls it
 *  on every opened conf, so a removed line means the default). */
void monitor_options_pmu_contention_conf_reset(void);

#endif

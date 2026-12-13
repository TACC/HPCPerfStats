/* Unit tests for stats_format_emit_* banner/schema/mark helpers. */
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "schema.h"
#include "stats.h"
#include "stats_text_format.h"

struct emit_capture {
  char buf[4096];
  size_t len;
};

static void capture_emit(void *opaque, const char *fmt, ...)
{
  va_list ap;
  struct emit_capture *cap = opaque;
  int n;

  va_start(ap, fmt);
  n = vsnprintf(cap->buf + cap->len, sizeof(cap->buf) - cap->len, fmt, ap);
  va_end(ap);
  if (n > 0)
    cap->len += (size_t)n;
}

static void test_emit_property_banner(void)
{
  struct emit_capture cap;
  const char *first_nl;
  const char *second_nl;

  memset(&cap, 0, sizeof(cap));
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "aarch64", "6.1.0", "#1", 12345ULL,
                                    "x86_64-ver3.0-debug-slowtier1");
  assert(strstr(cap.buf, "$hpcperfstats 1.2.3\n") != NULL);
  assert(strstr(cap.buf, "$hostname node1\n") != NULL);
  assert(strstr(cap.buf, "$uname Linux aarch64 6.1.0 #1\n") != NULL);
  assert(strstr(cap.buf, "$uptime 12345\n") != NULL);
  /* Default before any CPU counter backend resolved a mode. */
  assert(strstr(cap.buf, "$build x86_64-ver3.0-debug-slowtier1\n$sentinels 4\n"
                         "$cpu_counter_mode n/a auto rotated 1\n") != NULL);
  /* listend host is second $ line */
  first_nl = strchr(cap.buf, '\n');
  assert(first_nl != NULL);
  second_nl = strchr(first_nl + 1, '\n');
  assert(second_nl != NULL);
  assert(strncmp(first_nl + 1, "$hostname ", 10) == 0);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "aarch64", "6.1.0", "#1", 12345ULL, NULL);
  assert(strstr(cap.buf, "$uptime 12345\n") != NULL);
  assert(strstr(cap.buf, "$build") == NULL);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "aarch64", "6.1.0", "#1", 12345ULL, "");
  assert(strstr(cap.buf, "$build") == NULL);

  /* Sentinels are always on, with or without a slug; the mode line follows them. */
  assert(strstr(cap.buf, "$uptime 12345\n$sentinels 4\n$cpu_counter_mode n/a auto rotated 1\n") !=
         NULL);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_set_cpu_counter_mode("reduced", "auto");
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "x86_64", "6.1.0", "#1", 12345ULL, "slug");
  assert(strstr(cap.buf, "$build slug\n$sentinels 4\n$cpu_counter_mode reduced auto rotated 1\n") !=
         NULL);
  assert(strncmp(strchr(cap.buf, '\n') + 1, "$hostname node1\n", 16) == 0);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_set_cpu_counter_mode("full", "full");
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "x86_64", "6.1.0", "#1", 12345ULL, "slug");
  assert(strstr(cap.buf, "$cpu_counter_mode full full rotated 1\n") != NULL);
  /* The longest mode name fits both fields uncut (Grace prints a mode too). */
  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_set_cpu_counter_mode("reduced", "reduced");
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "aarch64", "6.1.0", "#1", 12345ULL, "slug");
  assert(strstr(cap.buf, "$cpu_counter_mode reduced reduced rotated 1\n") != NULL);

  /* NULL arguments fall back to the defaults; an over-long name is cut, never overflows. */
  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_set_cpu_counter_mode(NULL, NULL);
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "aarch64", "6.1.0", "#1", 12345ULL, "slug");
  assert(strstr(cap.buf, "$cpu_counter_mode n/a auto rotated 1\n") != NULL);
  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_set_cpu_counter_mode("0123456789abcdef", "full");
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "aarch64", "6.1.0", "#1", 12345ULL, "slug");
  assert(strstr(cap.buf, "$cpu_counter_mode 0123456 full rotated 1\n") != NULL);
  stats_format_set_cpu_counter_mode("n/a", "auto");

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_emit_property_banner(NULL, &cap, '$', "x", "y", "z", "L", "m", "r", "v", 0ULL,
                                    "slug");
  assert(cap.len == 0);
}

static void test_emit_schema_line(void)
{
  struct stats_type type;
  struct emit_capture cap;

  memset(&type, 0, sizeof(type));
  snprintf(type.st_name, sizeof(type.st_name), "%s", "host_mem");
  assert(schema_init(&type.st_schema, "mem_total,E,U=kB mem_free,E") == 0);

  memset(&cap, 0, sizeof(cap));
  stats_format_emit_schema_line(capture_emit, &cap, '!', &type);
  assert(strstr(cap.buf, "!host_mem") != NULL);
  assert(strstr(cap.buf, " mem_total,E,U=kB") != NULL);
  assert(strstr(cap.buf, " mem_free,E\n") != NULL);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_emit_schema_line(NULL, &cap, '!', &type);
  assert(cap.len == 0);

  schema_destroy(&type.st_schema);
}

/* The banner carries the core rotation group count; 0 and 1 both mean nothing rotates. */
static void test_emit_banner_rotated_groups(void)
{
  struct emit_capture cap;

  memset(&cap, 0, sizeof(cap));
  stats_format_set_cpu_counter_mode("reduced", "auto");
  stats_format_set_cpu_counter_rotated(3);
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "x86_64", "6.1.0", "#1", 1ULL, "slug");
  assert(strstr(cap.buf, "$cpu_counter_mode reduced auto rotated 3\n") != NULL);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_set_cpu_counter_rotated(0);
  stats_format_emit_property_banner(capture_emit, &cap, '$', "hpcperfstats", "1.2.3", "node1",
                                    "Linux", "x86_64", "6.1.0", "#1", 1ULL, "slug");
  assert(strstr(cap.buf, "$cpu_counter_mode reduced auto rotated 1\n") != NULL);
  stats_format_set_cpu_counter_mode("n/a", "auto");
  stats_format_set_cpu_counter_rotated(1);
}

/* A header request is taken exactly once. */
static void test_header_request_taken_once(void)
{
  assert(stats_format_take_header_request() == 0);
  stats_format_request_header();
  stats_format_request_header();
  assert(stats_format_take_header_request() == 1);
  assert(stats_format_take_header_request() == 0);
}

/* G=<n> is a runtime option, absent from KEYS, printed last on rotated keys only and cleared by
 * 1; the schema parser reads it back. */
static void test_emit_schema_rotation_option(void)
{
  struct stats_type type;
  struct emit_capture cap;
  struct schema_entry *se;
  char tok[] = "fp_x,E,W=48,G=3";
  char one[] = "fp_y,E,G=1";

  memset(&type, 0, sizeof(type));
  snprintf(type.st_name, sizeof(type.st_name), "%s", "host_cpu_hw");
  assert(schema_init(&type.st_schema, "cycles,E,W=48 fp_x,E,W=48 slow,E,R=S") == 0);
  assert(schema_set_rotation_groups(&type.st_schema, "fp_x", 3) == 0);
  assert(schema_set_rotation_groups(&type.st_schema, "slow", 2) == 0);
  assert(schema_set_rotation_groups(&type.st_schema, "absent", 2) == -1);
  assert(schema_set_rotation_groups(NULL, "fp_x", 2) == -1);
  assert(schema_set_rotation_groups(&type.st_schema, NULL, 2) == -1);

  memset(&cap, 0, sizeof(cap));
  stats_format_emit_schema_line(capture_emit, &cap, '!', &type);
  assert(strcmp(cap.buf, "!host_cpu_hw cycles,E,W=48 fp_x,E,W=48,G=3 slow,E,R=S,G=2\n") == 0);

  assert(schema_set_rotation_groups(&type.st_schema, "fp_x", 1) == 0);
  assert(schema_set_rotation_groups(&type.st_schema, "slow", 0) == 0);
  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_emit_schema_line(capture_emit, &cap, '!', &type);
  assert(strcmp(cap.buf, "!host_cpu_hw cycles,E,W=48 fp_x,E,W=48 slow,E,R=S\n") == 0);
  schema_destroy(&type.st_schema);

  se = parse_schema_entry(tok);
  assert(se != NULL && se->se_rotated_g == 3 && se->se_width == 48);
  free(se->se_unit);
  free(se);
  se = parse_schema_entry(one);
  assert(se != NULL && se->se_rotated_g == 0);
  free(se);
}

static void test_emit_mark_multiline(void)
{
  struct emit_capture cap;

  memset(&cap, 0, sizeof(cap));
  stats_format_emit_mark_multiline(capture_emit, &cap, '%', "one\ntwo");
  assert(strstr(cap.buf, "%one\n") != NULL);
  assert(strstr(cap.buf, "%two\n") != NULL);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_emit_mark_multiline(capture_emit, &cap, '%', "solo");
  assert(strstr(cap.buf, "%solo\n") != NULL);

  cap.len = 0;
  cap.buf[0] = '\0';
  stats_format_emit_mark_multiline(NULL, &cap, '%', "x");
  stats_format_emit_mark_multiline(capture_emit, &cap, '%', NULL);
  assert(cap.len == 0);
}

int main(void)
{
  test_emit_property_banner();
  test_emit_schema_line();
  test_emit_banner_rotated_groups();
  test_header_request_taken_once();
  test_emit_schema_rotation_option();
  test_emit_mark_multiline();
  printf("test_schema_emit passed\n");
  return 0;
}

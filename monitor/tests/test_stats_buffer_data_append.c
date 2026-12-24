#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "stats_buffer_data_append.h"

/* Drives the production va_list entry point the way stats_buffer.c / stats_buffer_rows.c do. */
static int append_vfmt(char **data, size_t *len, size_t *cap, const char *fmt, ...)
    __attribute__((format(printf, 4, 5)));
static int append_vfmt(char **data, size_t *len, size_t *cap, const char *fmt, ...)
{
  va_list ap;
  int r;

  va_start(ap, fmt);
  r = stats_buffer_data_append_vfmt(data, len, cap, fmt, ap);
  va_end(ap);
  return r;
}

int main(void)
{
  char *d = strdup("");
  assert(d != NULL);
  size_t len = 0;
  size_t cap = 1;

  assert(append_vfmt(&d, &len, &cap, "%s", "ab") == 0);
  assert(len == 2u && strcmp(d, "ab") == 0);

  assert(append_vfmt(&d, &len, &cap, "%s", "cd") == 0);
  assert(len == 4u && strcmp(d, "abcd") == 0);

  for (int i = 0; i < 100; i++)
    assert(append_vfmt(&d, &len, &cap, "x") == 0);
  assert(len == 4u + 100u);
  assert(d[len] == '\0');

  assert(stats_buffer_data_append_bytes(&d, &len, &cap, "z", 1) == 0);
  assert(len == 4u + 100u + 1u && d[len] == '\0' && d[len - 1] == 'z');

  /* Overflow: n near SIZE_MAX must fail without wrapping. */
  assert(stats_buffer_data_append_bytes(&d, &len, &cap, "x", (size_t)-2) < 0);

  /* Shrink: capacity drops to len + 1, the text and its NUL stay; a fitting buffer is kept. */
  assert(cap > len + 1);
  stats_buffer_data_shrink(&d, len, 0, &cap);
  assert(cap == len + 1 && d[len] == '\0' && d[len - 1] == 'z' && strncmp(d, "abcd", 4) == 0);
  {
    const char *before = d;

    stats_buffer_data_shrink(&d, len, 0, &cap);
    assert(d == before && cap == len + 1);
  }
  stats_buffer_data_shrink(NULL, len, 0, &cap);
  stats_buffer_data_shrink(&d, len, 0, NULL);
  assert(cap == len + 1);

  /* Spare room: a tight buffer grows to len + 1 + spare, the text stays. */
  stats_buffer_data_shrink(&d, len, 300, &cap);
  assert(cap == len + 1 + 300 && d[len] == '\0' && strncmp(d, "abcd", 4) == 0);
  d[len + 300] = 'y'; /* the spare room is writable */

  free(d);
  printf("test_stats_buffer_data_append passed\n");
  return 0;
}

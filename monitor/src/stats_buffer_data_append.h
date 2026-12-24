/* Growable UTF-8 buffer helpers for RabbitMQ payload assembly. */
#ifndef STATS_BUFFER_DATA_APPEND_H
#define STATS_BUFFER_DATA_APPEND_H

#include <stdarg.h>
#include <stddef.h>

int stats_buffer_data_append_vfmt(char **data, size_t *len, size_t *cap, const char *fmt,
                                  va_list ap);
int stats_buffer_data_append_bytes(char **data, size_t *len, size_t *cap, const void *p, size_t n);
/* Resize the buffer to len + 1 + spare bytes (text, NUL and spare room); on realloc failure it is
 * kept as is. */
void stats_buffer_data_shrink(char **data, size_t len, size_t spare, size_t *cap);

#endif

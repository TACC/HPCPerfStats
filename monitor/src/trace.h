#ifndef _TRACE_H_
#define _TRACE_H_
#include <stdio.h>
#include <errno.h>
#include <stdlib.h>
#include <syslog.h>

/* Release uses syslog; DEBUG mirrors diagnostics to stdout for foreground runs. */
#ifdef DEBUG
#define ERROR(fmt, ...) fprintf(stdout, "%s:%d: " fmt, __func__, __LINE__, ##__VA_ARGS__)
#define TRACE ERROR
#else
static inline void TRACE(const char *fmt, ...)
{
  (void)fmt;
}
#define ERROR(fmt, ...) syslog(LOG_ERR, "%s: " fmt, program_invocation_short_name, ##__VA_ARGS__)
#endif

#endif

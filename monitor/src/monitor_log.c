#include "monitor_log.h"

#include <stdarg.h>
#include <errno.h>
#include <stdio.h>
#include <syslog.h>

static FILE *g_monitor_stream;

FILE *monitor_log_get_stream(void)
{
  return g_monitor_stream != NULL ? g_monitor_stream : stderr;
}

void monitor_log_set_stream(FILE *stream)
{
  g_monitor_stream = stream;
}

void monitor_log_info(const char *fmt, ...)
{
  va_list ap;
  FILE *out;

  if (fmt == NULL)
    return;
  out = monitor_log_get_stream();

  va_start(ap, fmt);
  vfprintf(out, fmt, ap);
  va_end(ap);
}

void monitor_log_warn(const char *fmt, ...)
{
  va_list ap;

  if (fmt == NULL)
    return;
  va_start(ap, fmt);
#ifdef DEBUG
  /* Under systemd stdout is the journal socket, which glibc buffers fully; flush so the line
   * reaches the journal when logged. */
  vfprintf(stdout, fmt, ap);
  fflush(stdout);
#else
  {
    char buf[2048];

    vsnprintf(buf, sizeof(buf), fmt, ap);
    syslog(LOG_WARNING, "%s: %s", program_invocation_short_name, buf);
  }
#endif
  va_end(ap);
}

void monitor_log_error(const char *fmt, ...)
{
  va_list ap;

  if (fmt == NULL)
    return;
  va_start(ap, fmt);
#ifdef DEBUG
  vfprintf(stdout, fmt, ap);
  fflush(stdout);
#else
  {
    char buf[2048];

    vsnprintf(buf, sizeof(buf), fmt, ap);
    syslog(LOG_ERR, "%s: %s", program_invocation_short_name, buf);
  }
#endif
  va_end(ap);
}

#ifdef DEBUG
void monitor_log_debug(const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  vfprintf(stdout, fmt, ap);
  va_end(ap);
}

void monitor_log_line_buffer_stdout(void)
{
  setvbuf(stdout, NULL, _IOLBF, 0);
}
#endif

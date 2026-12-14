/* host_opa MAD failure backoff and first-fail report - always compiled (oib and umad paths). */
#include <stdarg.h>
#include <time.h>

#include "opa_mad_backoff.h"
#include "monitor_log.h"
#include "monitor_release_log.h"
#include "trace.h"

static unsigned long g_opa_mad_fail_streak;
static time_t g_opa_mad_skip_until;

void opa_mad_note_success(void)
{
  g_opa_mad_fail_streak = 0;
  g_opa_mad_skip_until = 0;
}

void opa_mad_report_fail(const char *fmt, ...)
{
  va_list ap;
  char buf[256];

  if (!monitor_release_fail_note(MONITOR_REL_FAIL_OPA_MAD, monitor_release_log_first_only()))
    return;
  va_start(ap, fmt);
  vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  ERROR("%s", buf);
}

void opa_mad_note_failure(void)
{
  time_t now;
  int arm_skip = 0;

  g_opa_mad_fail_streak++;
  if (g_opa_mad_fail_streak < OPA_MAD_FAIL_STREAK_MAX)
    return;
  now = time(NULL);
  if (now > 0) {
    /* Warn once when first entering (or re-arming) the skip window. */
    if (g_opa_mad_skip_until <= 0 || now >= g_opa_mad_skip_until)
      arm_skip = 1;
    g_opa_mad_skip_until = now + OPA_MAD_BACKOFF_SEC;
  }
  if (arm_skip)
    monitor_log_warn(
        "host_opa MAD: too many failures (%lu), skipping for %ds (other sources continue)\n",
        g_opa_mad_fail_streak, OPA_MAD_BACKOFF_SEC);
}

int opa_mad_collect_cycle_ok(void)
{
  time_t now;

  if (g_opa_mad_fail_streak < OPA_MAD_FAIL_STREAK_MAX)
    return 1;
  now = time(NULL);
  if (now <= 0 || g_opa_mad_skip_until <= 0 || now >= g_opa_mad_skip_until) {
    g_opa_mad_fail_streak = 0;
    g_opa_mad_skip_until = 0;
    return 1;
  }
  return 0;
}

void opa_mad_test_reset_backoff(void)
{
  g_opa_mad_fail_streak = 0;
  g_opa_mad_skip_until = 0;
}

void opa_mad_test_set_fail_streak(unsigned long n)
{
  g_opa_mad_fail_streak = n;
  if (n >= OPA_MAD_FAIL_STREAK_MAX) {
    time_t now = time(NULL);
    g_opa_mad_skip_until = (now > 0) ? now + OPA_MAD_BACKOFF_SEC : 1;
  }
}

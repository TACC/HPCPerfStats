/* dcgm_watch_policy - dcgmWatchFields cadence tied to the daemon's collect interval, and the
 * sample-count backoff for retrying a failed DCGM prepare. */
#include <limits.h>
#include <math.h>
#include <stddef.h>

#include "dcgm_watch_policy.h"

static double g_dcgm_watch_interval_s;

void dcgm_watch_policy_set_interval(double interval_s)
{
  g_dcgm_watch_interval_s = (isfinite(interval_s) && interval_s > 0.0) ? interval_s : 0.0;
}

int dcgm_watch_policy_get(long long fallback_update_us, struct dcgm_watch_policy *out)
{
  int from_interval = g_dcgm_watch_interval_s > 0.0;
  long long us =
      from_interval ? (long long)llround(g_dcgm_watch_interval_s * 1e6) : fallback_update_us;

  if (out == NULL)
    return -1;
  if (us < DCGM_WATCH_MIN_UPDATE_US)
    us = DCGM_WATCH_MIN_UPDATE_US;
  if (us > DCGM_WATCH_MAX_UPDATE_US)
    us = DCGM_WATCH_MAX_UPDATE_US;
  out->update_us = us;
  out->keep_age_s = 2.0 * (double)us / 1e6;
  out->keep_samples = DCGM_WATCH_KEEP_SAMPLES;
  return from_interval ? 0 : 1;
}

int dcgm_retry_backoff_due(struct dcgm_retry_backoff *b)
{
  if (b->wait == 0)
    return 1;
  b->wait--;
  return 0;
}

void dcgm_retry_backoff_fail(struct dcgm_retry_backoff *b)
{
  if (b->failures < UINT_MAX)
    b->failures++;
  /* Waits of 0, 1, 3, 7, 15 samples put attempts 1, 2, 4, 8, 16 samples apart. */
  b->wait = b->failures > 5 ? DCGM_RETRY_MAX_SAMPLES - 1 : (1u << (b->failures - 1)) - 1;
}

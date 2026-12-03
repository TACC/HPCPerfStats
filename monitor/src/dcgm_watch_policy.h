/* dcgm_watch_policy - dcgmWatchFields cadence tied to the daemon's collect interval, and the
 * sample-count backoff for retrying a failed DCGM prepare.
 *
 * The daemon reads DCGM values once per sample (dcgmGetLatestValues), so DCGM refreshing
 * fields faster than sample_freq, or keeping an hour of history, is pure overhead. Pure C,
 * no DCGM headers: linked into every build, set by the daemon on conf load/SIGHUP.
 */
#ifndef DCGM_WATCH_POLICY_H
#define DCGM_WATCH_POLICY_H

#define DCGM_WATCH_MIN_UPDATE_US 1000000LL    /* never refresh faster than 1 s */
#define DCGM_WATCH_MAX_UPDATE_US 3600000000LL /* nor slower than 1 h */
#define DCGM_WATCH_KEEP_SAMPLES 2             /* latest value plus one spare */

struct dcgm_watch_policy {
  long long update_us; /* dcgmWatchFields updateFreq */
  double keep_age_s;   /* maxKeepAge: two refresh periods */
  int keep_samples;    /* maxKeepSamples */
};

/**
 * Record the collect interval (sample_freq). A non-finite or non-positive value clears it,
 * so callers fall back to their own refresh.
 */
void dcgm_watch_policy_set_interval(double interval_s);

/**
 * Fill @p out for one dcgmWatchFields call.
 * @param fallback_update_us refresh to use when no interval is recorded (the caller's
 *        historical value, e.g. 1 s for CPU, 10 s for GPU); clamped like the interval.
 * @return 0 from the recorded interval, 1 from the fallback, -1 when @p out is NULL.
 */
int dcgm_watch_policy_get(long long fallback_update_us, struct dcgm_watch_policy *out);

/* Prepare retry backoff, counted in samples: after the n-th consecutive failure the next attempt
 * comes 1, 2, 4, 8, 16, then DCGM_RETRY_MAX_SAMPLES samples later. Caller-owned state; a zeroed
 * struct (fresh, or after a success) attempts at once. */
#define DCGM_RETRY_MAX_SAMPLES 20

struct dcgm_retry_backoff {
  unsigned int failures; /* consecutive failed attempts (saturates) */
  unsigned int wait;     /* samples still to skip before the next attempt */
};

/** One sample: 1 when an attempt is due now, 0 when this sample is skipped. */
int dcgm_retry_backoff_due(struct dcgm_retry_backoff *b);

/** Record a failed attempt and schedule the next one. */
void dcgm_retry_backoff_fail(struct dcgm_retry_backoff *b);

#endif

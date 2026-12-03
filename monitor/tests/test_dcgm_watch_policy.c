/* dcgm_watch_policy: DCGM dcgmWatchFields cadence follows the daemon's collect interval.
 *
 * On Horizon c122-018 (sample_freq 60 s) the DCGM
 * CPU watches refreshed every 1 s and kept 3600 samples per field, costing ~157 core-s/h in the
 * sysmon module while the daemon only read the latest value once per sample.
 */
#include <assert.h>
#include <limits.h>
#include <math.h>
#include <stddef.h>
#include <stdio.h>

#include "dcgm_watch_policy.h"

static void test_dcgm_watch_policy_follows_interval(void)
{
  struct dcgm_watch_policy p;

  dcgm_watch_policy_set_interval(60.0);
  assert(dcgm_watch_policy_get(1000000LL, &p) == 0);
  assert(p.update_us == 60000000LL);
  assert(p.keep_age_s == 120.0);
  assert(p.keep_samples == DCGM_WATCH_KEEP_SAMPLES);

  /* GPU and CPU callers get the same cadence once the interval is known. */
  assert(dcgm_watch_policy_get(10000000LL, &p) == 0);
  assert(p.update_us == 60000000LL);
}

static void test_dcgm_watch_policy_clamps(void)
{
  struct dcgm_watch_policy p;

  dcgm_watch_policy_set_interval(0.1); /* DEBUG fast mode */
  assert(dcgm_watch_policy_get(1000000LL, &p) == 0);
  assert(p.update_us == DCGM_WATCH_MIN_UPDATE_US);
  assert(p.keep_age_s == 2.0);

  dcgm_watch_policy_set_interval(86400.0);
  assert(dcgm_watch_policy_get(1000000LL, &p) == 0);
  assert(p.update_us == DCGM_WATCH_MAX_UPDATE_US);
  assert(p.keep_age_s == 7200.0);
}

static void test_dcgm_watch_policy_fallback_when_unset_or_invalid(void)
{
  struct dcgm_watch_policy p;
  const double bad[] = {0.0, -5.0, NAN, INFINITY};
  size_t i;

  /* Batch client never sets an interval: each caller keeps its historical refresh. */
  dcgm_watch_policy_set_interval(0.0);
  assert(dcgm_watch_policy_get(10000000LL, &p) == 1);
  assert(p.update_us == 10000000LL && p.keep_age_s == 20.0 && p.keep_samples == 2);

  for (i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
    dcgm_watch_policy_set_interval(60.0);
    dcgm_watch_policy_set_interval(bad[i]); /* invalid input clears, never keeps stale */
    assert(dcgm_watch_policy_get(1000000LL, &p) == 1);
    assert(p.update_us == 1000000LL);
  }

  /* A bad fallback is clamped too, so DCGM never sees 0 or a negative frequency. */
  assert(dcgm_watch_policy_get(0LL, &p) == 1);
  assert(p.update_us == DCGM_WATCH_MIN_UPDATE_US);
}

static void test_dcgm_watch_policy_rejects_null(void)
{
  dcgm_watch_policy_set_interval(60.0);
  assert(dcgm_watch_policy_get(1000000LL, NULL) == -1);
  dcgm_watch_policy_set_interval(0.0);
}

/* Sample index of the n-th attempt when every attempt fails, starting at sample 0. */
static void backoff_attempt_samples(struct dcgm_retry_backoff *b, unsigned int *at, size_t n)
{
  unsigned int sample = 0;
  size_t got = 0;

  while (got < n) {
    if (dcgm_retry_backoff_due(b)) {
      at[got++] = sample;
      dcgm_retry_backoff_fail(b);
    }
    sample++;
  }
}

/* Regression: a failing DCGM prepare re-ran on every sample (engine start, warmup up to 10 s). */
static void test_dcgm_retry_backoff_sequence(void)
{
  static const unsigned int gaps[] = {1, 2, 4, 8, 16, 20, 20, 20};
  struct dcgm_retry_backoff b = {0};
  unsigned int at[sizeof(gaps) / sizeof(gaps[0]) + 1];
  size_t i;

  backoff_attempt_samples(&b, at, sizeof(at) / sizeof(at[0]));
  assert(at[0] == 0); /* a fresh state tries at once */
  for (i = 0; i < sizeof(gaps) / sizeof(gaps[0]); i++)
    assert(at[i + 1] - at[i] == gaps[i]);
  assert(b.failures == sizeof(at) / sizeof(at[0]));
}

static void test_dcgm_retry_backoff_resets_on_success(void)
{
  struct dcgm_retry_backoff b = {0};
  unsigned int at[4];

  backoff_attempt_samples(&b, at, 4); /* gaps 1, 2, 4: the next wait is 8 */
  assert(!dcgm_retry_backoff_due(&b));
  b = (struct dcgm_retry_backoff){0}; /* success */
  backoff_attempt_samples(&b, at, 2);
  assert(at[0] == 0 && at[1] == 1); /* back to the first step */
}

/* The failure count saturates instead of wrapping back to a 1-sample retry. */
static void test_dcgm_retry_backoff_saturates(void)
{
  struct dcgm_retry_backoff b = {UINT_MAX, 0};
  unsigned int at[2];

  backoff_attempt_samples(&b, at, 2);
  assert(b.failures == UINT_MAX);
  assert(at[1] - at[0] == DCGM_RETRY_MAX_SAMPLES);
}

int main(void)
{
  test_dcgm_watch_policy_follows_interval();
  test_dcgm_watch_policy_clamps();
  test_dcgm_watch_policy_fallback_when_unset_or_invalid();
  test_dcgm_watch_policy_rejects_null();
  test_dcgm_retry_backoff_sequence();
  test_dcgm_retry_backoff_resets_on_success();
  test_dcgm_retry_backoff_saturates();
  printf("test_dcgm_watch_policy: ok\n");
  return 0;
}

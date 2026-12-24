/*
 * spool_headroom: rate window, left_s bounds and the send-time `%spool` trailer text.
 */
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>

#include "spool_headroom.h"

#define SPAN 600.0

/* Steady input: 1000 bytes per record, one window add per 300 s send interval. */
static void fill_window(struct spool_headroom_window *w, unsigned long long records_per_send,
                        int sends)
{
  spool_headroom_window_reset(w);
  for (int i = 0; i < sends; i++)
    spool_headroom_window_add(w, records_per_send, records_per_send * 1000ULL, 300.0, SPAN);
}

static struct spool_headroom_in base_in(void)
{
  struct spool_headroom_in in = {0};

  in.t = 1767225660.5;
  in.ram_records = 10;
  in.spooled_records = 0;
  in.cap_records = 5760;
  in.ram_cap = 720;
  in.spool_bytes = 0;
  in.guard_bytes = 2ULL << 30;
  in.disk_avail_bytes = 1LL << 40;
  in.span_s = SPAN;
  return in;
}

static void test_records_bound(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  fill_window(&w, 10, 4);
  spool_headroom_compute(&in, &w, &h);
  /* 10 records per 300 s; 5750 free records -> 172500 s. */
  assert(h.bind == SPOOL_HEADROOM_BIND_RECORDS);
  assert(h.left_s == 172500);
  assert(h.t == in.t);
  assert(h.unsent_records == 10 && h.cap_records == 5760);
  assert(h.rate_records_per_s > 0.0333 && h.rate_records_per_s < 0.0334);
  assert(h.rate_bytes_per_s > 33.33 && h.rate_bytes_per_s < 33.34);
}

static void test_guard_and_disk_bounds(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  fill_window(&w, 10, 4);
  in.spool_bytes = in.guard_bytes - 333333ULL; /* about 10000 s at 33.3 B/s */
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_GUARD);
  assert(h.left_s == 9999 || h.left_s == 10000);

  in = base_in();
  in.disk_avail_bytes = 100000; /* 3000 s */
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_DISK);
  assert(h.left_s == 3000);
}

/* A failed statvfs (-1) skips only the disk bound. */
static void test_disk_unknown_skips_disk_only(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  fill_window(&w, 10, 4);
  in.disk_avail_bytes = -1;
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_RECORDS && h.left_s == 172500);
  assert(h.disk_avail_bytes == -1 && h.fallback == 0);
}

/* While appends fail only the RAM ring bounds the time; byte bounds are skipped. */
static void test_fallback_ram_bound(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  fill_window(&w, 10, 4);
  in.fallback = 1;
  in.ram_records = 120;
  in.disk_avail_bytes = 10; /* would bind at 0 s if it counted */
  in.spool_bytes = in.guard_bytes;
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_RAM);
  assert(h.left_s == 18000); /* (720 - 120) * 30 */
  assert(h.cap_records == 720 && h.fallback == 1);
}

static void test_no_record_cap_and_clamp(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  fill_window(&w, 10, 4);
  in.cap_records = 0;
  spool_headroom_compute(&in, &w, &h);
  assert(h.cap_records == -1);
  assert(h.bind == SPOOL_HEADROOM_BIND_GUARD);

  in = base_in();
  in.spooled_records = 9000; /* more unsent than the cap */
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_RECORDS && h.left_s == 0);
  assert(h.unsent_records == 9010);
}

/* Nothing inserted over a whole span: no rate, so no bound can be trusted. */
static void test_zero_rate_reports_warmup_zero(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  fill_window(&w, 0, 4);
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_WARMUP && h.left_s == 0);
}

/* Until the window covers the span the record rate is unknown: byte bounds only. */
static void test_warmup(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  spool_headroom_window_reset(&w);
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_WARMUP && h.left_s == 0);

  spool_headroom_window_add(&w, 10, 10000, 300.0, SPAN);
  in.disk_avail_bytes = 100000; /* 3000 s at 33.3 B/s */
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_WARMUP);
  assert(h.left_s == 3000);

  /* The record bound is not used in warm-up, even when it would be the tighter one. */
  in = base_in();
  in.cap_records = 20;
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_WARMUP && h.left_s > 1000000);

  /* A fallback in warm-up has no usable bound at all. */
  in.fallback = 1;
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_WARMUP && h.left_s == 0);
  in.fallback = 0;

  spool_headroom_window_add(&w, 10, 10000, 300.0, SPAN);
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_RECORDS && h.left_s == 300);
}

/* A node split between N jobs writes N records per tick: left_s is N times smaller. */
static void test_shared_node_rate(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h1, h4;

  in.disk_avail_bytes = -1;
  in.guard_bytes = 1ULL << 50;
  fill_window(&w, 10, 4);
  spool_headroom_compute(&in, &w, &h1);
  fill_window(&w, 40, 4);
  spool_headroom_compute(&in, &w, &h4);
  assert(h1.bind == SPOOL_HEADROOM_BIND_RECORDS && h4.bind == SPOOL_HEADROOM_BIND_RECORDS);
  assert(h1.left_s == 4 * h4.left_s);
}

/* The window keeps its newest slots once driven past SPOOL_HEADROOM_WINDOW_SLOTS. */
static void test_window_cap_keeps_newest(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  spool_headroom_window_reset(&w);
  for (int i = 0; i < 3 * SPOOL_HEADROOM_WINDOW_SLOTS; i++)
    spool_headroom_window_add(&w, 1000, 1000000, 300.0, SPAN);
  for (int i = 0; i < 2; i++)
    spool_headroom_window_add(&w, 10, 10000, 300.0, SPAN);
  assert(w.count == SPOOL_HEADROOM_WINDOW_SLOTS);
  spool_headroom_compute(&in, &w, &h);
  assert(h.left_s == 172500);
}

/* Short intervals merge into one slot, so a span longer than 16 send intervals still fills. */
static void test_short_intervals_merge(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  in.span_s = 3600.0;
  spool_headroom_window_reset(&w);
  for (int i = 0; i < 60; i++)
    spool_headroom_window_add(&w, 2, 2000, 60.0, 3600.0);
  assert(w.count <= SPOOL_HEADROOM_WINDOW_SLOTS);
  spool_headroom_compute(&in, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_RECORDS);
  assert(h.left_s == 172500);
}

/* The rate is averaged over the span, so a slow-tier burst in one interval is spread out. */
static void test_slow_tier_bytes_averaged(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  spool_headroom_window_reset(&w);
  spool_headroom_window_add(&w, 10, 10000, 300.0, SPAN);
  spool_headroom_window_add(&w, 10, 50000, 300.0, SPAN); /* @full samples are larger */
  spool_headroom_compute(&in, &w, &h);
  assert(h.rate_bytes_per_s > 99.99 && h.rate_bytes_per_s < 100.01);
}

static void test_null_inputs(void)
{
  struct spool_headroom_window w;
  struct spool_headroom_in in = base_in();
  struct spool_headroom h;

  spool_headroom_window_reset(NULL);
  spool_headroom_window_add(NULL, 1, 1, 1.0, SPAN);
  spool_headroom_window_reset(&w);
  spool_headroom_window_add(&w, 5, 5000, -3.0, SPAN); /* a negative interval is ignored */
  assert(w.count == 0);
  spool_headroom_compute(&in, NULL, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_WARMUP && h.left_s == 0);
  spool_headroom_compute(NULL, &w, &h);
  assert(h.bind == SPOOL_HEADROOM_BIND_WARMUP && h.left_s == 0);
  spool_headroom_compute(&in, &w, NULL);
}

static void test_format(void)
{
  struct spool_headroom h = {0};
  char buf[SPOOL_HEADROOM_MARK_MAX];
  int n;

  h.t = 1767225660.5;
  h.left_s = 172500;
  h.bind = SPOOL_HEADROOM_BIND_RECORDS;
  h.unsent_records = 10;
  h.cap_records = 5760;
  h.spool_bytes = 0;
  h.guard_bytes = 2ULL << 30;
  h.disk_avail_bytes = -1;
  h.rate_records_per_s = 1.0 / 30.0;
  h.rate_bytes_per_s = 33.4;
  h.dropped = 3;
  h.fallback = 0;
  n = spool_headroom_format(&h, buf, sizeof(buf));
  assert(n > 0 && (size_t)n == strlen(buf));
  assert(strcmp(buf, "%spool v=1 t=1767225660.500000 left_s=172500 bind=records "
                     "unsent_records=10 cap_records=5760 spool_bytes=0 guard_bytes=2147483648 "
                     "disk_avail_bytes=-1 rate_records_per_s=0.033333 rate_bytes_per_s=33 "
                     "dropped=3 fallback=0\n") == 0);

  h.bind = SPOOL_HEADROOM_BIND_WARMUP;
  assert(spool_headroom_format(&h, buf, sizeof(buf)) > 0);
  assert(strstr(buf, " bind=warmup ") != NULL);
  assert(strcmp(spool_headroom_bind_name(SPOOL_HEADROOM_BIND_GUARD), "guard") == 0);
  assert(strcmp(spool_headroom_bind_name(SPOOL_HEADROOM_BIND_DISK), "disk") == 0);
  assert(strcmp(spool_headroom_bind_name(SPOOL_HEADROOM_BIND_RAM), "ram") == 0);

  /* Too small a buffer is an error, never a cut line. */
  assert(spool_headroom_format(&h, buf, 20) < 0);
  assert(spool_headroom_format(NULL, buf, sizeof(buf)) < 0);
  assert(spool_headroom_format(&h, NULL, sizeof(buf)) < 0);
}

/* Every field at its widest still fits SPOOL_HEADROOM_MARK_MAX (listend scans the last 512). */
static void test_format_max_width_fits(void)
{
  struct spool_headroom h;
  char buf[SPOOL_HEADROOM_MARK_MAX];
  int n;

  h.t = 1e300;
  h.left_s = LLONG_MAX;
  h.bind = SPOOL_HEADROOM_BIND_WARMUP;
  h.unsent_records = LLONG_MIN;
  h.cap_records = LLONG_MIN;
  h.spool_bytes = ULLONG_MAX;
  h.guard_bytes = ULLONG_MAX;
  h.disk_avail_bytes = LLONG_MIN;
  h.rate_records_per_s = 1e300;
  h.rate_bytes_per_s = 1e300;
  h.dropped = ULLONG_MAX;
  h.fallback = 1;
  n = spool_headroom_format(&h, buf, sizeof(buf));
  assert(n > 0 && n < SPOOL_HEADROOM_MARK_MAX && n < 512);
  assert(buf[n - 1] == '\n' && strchr(buf, '\n') == buf + n - 1);
}

int main(void)
{
  test_records_bound();
  test_guard_and_disk_bounds();
  test_disk_unknown_skips_disk_only();
  test_fallback_ram_bound();
  test_no_record_cap_and_clamp();
  test_zero_rate_reports_warmup_zero();
  test_warmup();
  test_shared_node_rate();
  test_window_cap_keeps_newest();
  test_short_intervals_merge();
  test_slow_tier_bytes_averaged();
  test_null_inputs();
  test_format();
  test_format_max_width_fits();
  printf("test_spool_headroom: ok\n");
  return 0;
}

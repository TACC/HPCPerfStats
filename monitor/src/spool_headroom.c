/* Send-time spool headroom: rate window, left_s bounds and the `%spool` line (spool_headroom.h). */
#include <stdio.h>
#include <string.h>

#include "spool_headroom.h"

/* Largest values the line prints, so the widest line fits SPOOL_HEADROOM_MARK_MAX. */
#define SPOOL_HEADROOM_T_MAX 9999999999.0
#define SPOOL_HEADROOM_RATE_MAX 1e11
#define SPOOL_HEADROOM_LEFT_MAX 1e15

void spool_headroom_window_reset(struct spool_headroom_window *w)
{
  if (w != NULL)
    memset(w, 0, sizeof(*w));
}

void spool_headroom_window_add(struct spool_headroom_window *w, unsigned long long records,
                               unsigned long long bytes, double secs, double span_s)
{
  struct spool_headroom_slot *s;

  if (w == NULL || !(secs >= 0.0))
    return;
  if (w->count == 0 || w->slot[w->newest].secs >= span_s / SPOOL_HEADROOM_SLOT_DIV) {
    w->newest = (w->newest + 1) % SPOOL_HEADROOM_WINDOW_SLOTS;
    w->slot[w->newest] = (struct spool_headroom_slot){0};
    if (w->count < SPOOL_HEADROOM_WINDOW_SLOTS)
      w->count++;
  }
  s = &w->slot[w->newest];
  s->records += records;
  s->bytes += bytes;
  s->secs += secs;
}

/* Sum the newest slots until they cover span_s (or all of them). Returns 1 when covered. */
static int window_sum(const struct spool_headroom_window *w, double span_s,
                      struct spool_headroom_slot *sum)
{
  *sum = (struct spool_headroom_slot){0};
  for (int i = 0; w != NULL && i < w->count; i++) {
    const struct spool_headroom_slot *s =
        &w->slot[(w->newest - i + SPOOL_HEADROOM_WINDOW_SLOTS) % SPOOL_HEADROOM_WINDOW_SLOTS];

    sum->records += s->records;
    sum->bytes += s->bytes;
    sum->secs += s->secs;
    if (sum->secs >= span_s)
      return 1;
  }
  return 0;
}

/* Seconds until `room` units fill at `units` per `secs`; < 0 when there is no rate. */
static double bound_s(double room, unsigned long long units, double secs)
{
  if (units == 0 || !(secs > 0.0))
    return -1.0;
  return room > 0.0 ? room * secs / (double)units : 0.0;
}

static void take_bound(double s, enum spool_headroom_bind bind, double *best,
                       enum spool_headroom_bind *best_bind)
{
  if (s >= 0.0 && (*best < 0.0 || s < *best)) {
    *best = s;
    *best_bind = bind;
  }
}

void spool_headroom_compute(const struct spool_headroom_in *in,
                            const struct spool_headroom_window *w, struct spool_headroom *out)
{
  struct spool_headroom_slot sum;
  enum spool_headroom_bind bind = SPOOL_HEADROOM_BIND_WARMUP;
  double best = -1.0;
  int full;

  if (out == NULL)
    return;
  *out = (struct spool_headroom){.bind = SPOOL_HEADROOM_BIND_WARMUP, .disk_avail_bytes = -1};
  if (in == NULL)
    return;
  full = window_sum(w, in->span_s, &sum);
  out->t = in->t;
  out->unsent_records = in->ram_records + in->spooled_records;
  out->cap_records = in->fallback ? in->ram_cap : in->cap_records > 0 ? in->cap_records : -1;
  out->spool_bytes = in->spool_bytes;
  out->guard_bytes = in->guard_bytes;
  out->disk_avail_bytes = in->disk_avail_bytes;
  out->dropped = in->dropped;
  out->fallback = in->fallback;
  if (sum.secs > 0.0) {
    out->rate_records_per_s = (double)sum.records / sum.secs;
    out->rate_bytes_per_s = (double)sum.bytes / sum.secs;
  }

  if (in->fallback) {
    if (full)
      take_bound(bound_s((double)(in->ram_cap - in->ram_records), sum.records, sum.secs),
                 SPOOL_HEADROOM_BIND_RAM, &best, &bind);
  } else {
    if (full && in->cap_records > 0)
      take_bound(bound_s((double)(in->cap_records - out->unsent_records), sum.records, sum.secs),
                 SPOOL_HEADROOM_BIND_RECORDS, &best, &bind);
    take_bound(bound_s((double)in->guard_bytes - (double)in->spool_bytes, sum.bytes, sum.secs),
               SPOOL_HEADROOM_BIND_GUARD, &best, &bind);
    if (in->disk_avail_bytes >= 0)
      take_bound(bound_s((double)in->disk_avail_bytes, sum.bytes, sum.secs),
                 SPOOL_HEADROOM_BIND_DISK, &best, &bind);
  }
  /* Before the window covers the span every bound is a warm-up figure; no bound at all is 0. */
  if (!full || best < 0.0)
    bind = SPOOL_HEADROOM_BIND_WARMUP;
  if (best < 0.0)
    best = 0.0;
  out->bind = bind;
  out->left_s = (long long)(best < SPOOL_HEADROOM_LEFT_MAX ? best : SPOOL_HEADROOM_LEFT_MAX);
}

const char *spool_headroom_bind_name(enum spool_headroom_bind bind)
{
  switch (bind) {
  case SPOOL_HEADROOM_BIND_RECORDS:
    return "records";
  case SPOOL_HEADROOM_BIND_GUARD:
    return "guard";
  case SPOOL_HEADROOM_BIND_DISK:
    return "disk";
  case SPOOL_HEADROOM_BIND_RAM:
    return "ram";
  default:
    return "warmup";
  }
}

static double clamp_print(double v, double max)
{
  return v >= 0.0 ? (v < max ? v : max) : 0.0;
}

int spool_headroom_format(const struct spool_headroom *h, char *buf, size_t len)
{
  int n;

  if (h == NULL || buf == NULL || len == 0)
    return -1;
  n = snprintf(
      buf, len,
      "%%spool v=1 t=%.6f left_s=%lld bind=%s unsent_records=%lld cap_records=%lld "
      "spool_bytes=%llu guard_bytes=%llu disk_avail_bytes=%lld rate_records_per_s=%.6f "
      "rate_bytes_per_s=%.0f dropped=%llu fallback=%d\n",
      clamp_print(h->t, SPOOL_HEADROOM_T_MAX), h->left_s, spool_headroom_bind_name(h->bind),
      h->unsent_records, h->cap_records, h->spool_bytes, h->guard_bytes, h->disk_avail_bytes,
      clamp_print(h->rate_records_per_s, SPOOL_HEADROOM_RATE_MAX),
      clamp_print(h->rate_bytes_per_s, SPOOL_HEADROOM_RATE_MAX), h->dropped, h->fallback != 0);
  if (n < 0 || (size_t)n >= len) {
    buf[0] = '\0';
    return -1;
  }
  return n;
}

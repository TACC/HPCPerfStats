/* Send-time spool headroom: how many more seconds of samples the node can hold if nothing is
 * sent after the moment the message is built, and the `%spool` line that reports it as the last
 * line of every published body (docs/RAW_DATA_FORMAT.md, "Mark lines").
 *
 * The rate window records inserts per send call; the rate is taken over the newest slots that
 * cover span_s seconds (max(sample_freq_slow, 2 * send_freq), so slow-tier samples are averaged
 * in). Until the window covers span_s the record rate is unknown (bind=warmup): only the byte
 * bounds apply, from the bytes seen so far. Pure: no syscalls, no allocation. */
#ifndef SPOOL_HEADROOM_H
#define SPOOL_HEADROOM_H

#include <stddef.h>

/* Rate window slots. A slot closes once it covers span_s / SPOOL_HEADROOM_SLOT_DIV seconds, so
 * the window always reaches span_s however short the send intervals are. */
#define SPOOL_HEADROOM_WINDOW_SLOTS 16
#define SPOOL_HEADROOM_SLOT_DIV 8
/* Room for the `%spool` line with every field at its widest, its "\n" and the NUL; stays under
 * the 512-byte tail listend scans for the line. Every published buffer reserves it. */
#define SPOOL_HEADROOM_MARK_MAX 384

enum spool_headroom_bind {
  SPOOL_HEADROOM_BIND_RECORDS,
  SPOOL_HEADROOM_BIND_GUARD,
  SPOOL_HEADROOM_BIND_DISK,
  SPOOL_HEADROOM_BIND_RAM,
  SPOOL_HEADROOM_BIND_WARMUP,
};

struct spool_headroom_slot {
  unsigned long long records;
  unsigned long long bytes; /* record bytes plus their spool framing */
  double secs;
};

struct spool_headroom_window {
  struct spool_headroom_slot slot[SPOOL_HEADROOM_WINDOW_SLOTS];
  int newest; /* index of the open slot */
  int count;  /* slots in use, at most SPOOL_HEADROOM_WINDOW_SLOTS */
};

struct spool_headroom_in {
  double t;                       /* CLOCK_REALTIME when the message is built */
  long long ram_records;          /* RAM ring entries */
  long long spooled_records;      /* unsent records on disk */
  long long cap_records;          /* spool record cap; <= 0: none */
  long long ram_cap;              /* RAM ring cap while spool appends fail */
  unsigned long long spool_bytes; /* spool files on disk */
  unsigned long long guard_bytes; /* spool byte guard */
  long long disk_avail_bytes;     /* free bytes of the spool filesystem; -1 unknown */
  unsigned long long dropped;     /* spool retention drops (total) */
  int fallback;                   /* 1 while spool appends fail */
  double span_s;                  /* rate window span */
};

struct spool_headroom {
  double t;
  long long left_s;
  enum spool_headroom_bind bind;
  long long unsent_records;
  long long cap_records; /* ram_cap while fallback, -1 without a record cap */
  unsigned long long spool_bytes;
  unsigned long long guard_bytes;
  long long disk_avail_bytes;
  double rate_records_per_s;
  double rate_bytes_per_s;
  unsigned long long dropped;
  int fallback;
};

void spool_headroom_window_reset(struct spool_headroom_window *w);

/* Add the inserts of one interval of secs seconds (secs < 0 is ignored). */
void spool_headroom_window_add(struct spool_headroom_window *w, unsigned long long records,
                               unsigned long long bytes, double secs, double span_s);

/* left_s is the floor of the smallest bound, at least 0: records (cap - unsent), guard
 * (guard - spool bytes) and disk (free bytes) over the measured rates; while fallback only the
 * RAM ring (ram_cap - ram_records). Without a full window, or with no bound at all, bind is
 * warmup and only the byte bounds count (0 when there is none). NULL in or w: warmup, 0. */
void spool_headroom_compute(const struct spool_headroom_in *in,
                            const struct spool_headroom_window *w, struct spool_headroom *out);

/* Write the `%spool v=1 ...` line with its "\n". Returns its length, or -1 when buf is too small
 * (nothing usable is written) or an argument is NULL. */
int spool_headroom_format(const struct spool_headroom *h, char *buf, size_t len);

const char *spool_headroom_bind_name(enum spool_headroom_bind bind);

#endif

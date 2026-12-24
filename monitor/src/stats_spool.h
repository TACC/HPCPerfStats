/* Disk spool for samples the broker has not accepted yet.
 *
 * Records live in segments spool-<16-digit seq>.sfs under the dumpfile directory. Each record
 * is framed as "#spool <bytes>\n" followed by exactly <bytes> of payload (the full sf_data,
 * including the leading "\n" of a sample and a whole `$` record). A segment rotates at
 * STATS_SPOOL_SEG_RECORDS records or STATS_SPOOL_SEG_BYTES bytes. spool.cursor holds
 * "file=<name> offset=<bytes>\n" for the next unsent record. Legacy YYYY-MM-DD.sf dumpfiles
 * found at open drain first, split into records the way they were written.
 *
 * Two positions: the cursor (committed: the broker acked everything before it) and the read
 * position, ahead of it by the batches published and awaiting an ack. stats_spool_next_batch()
 * reads at the read position, stats_spool_mark_sent() moves it past a published batch,
 * stats_spool_commit() moves the cursor on the ack, and stats_spool_rewind() puts the read
 * position back on the cursor so unacked batches are sent again.
 *
 * Retention keeps at least record_cap unsent records (the oldest segment is dropped only while
 * the rest still hold record_cap) and at most record_cap + STATS_SPOOL_SEG_RECORDS; the byte
 * guard bounds the files in every case. When a dropped segment held an unsent `$` record, the
 * newest one is returned by the next stats_spool_next_batch() before any spooled record.
 *
 * Page cache: each record write starts writeback of its range (sync_file_range), the range
 * written before the previous stats_spool_tick() is dropped (POSIX_FADV_DONTNEED) on the next
 * one, and rotation, consumed reads and retired files are dropped as well. Only close() syncs.
 *
 * Write failure: stats_spool_append() returns -errno, the spool reports fallback (the caller
 * keeps up to STATS_SPOOL_RAM_FALLBACK_SEC of samples in its RAM ring), and appends return
 * the same error without touching the disk until STATS_SPOOL_RETRY_SEC have passed on the
 * monotonic clock. In DEBUG builds the fault point "spool_write" (subject: segment name)
 * forces a write failure.
 *
 * Single-threaded: the caller serializes every call on one struct stats_spool. */
#ifndef STATS_SPOOL_H
#define STATS_SPOOL_H

#include <stddef.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <time.h>

#define STATS_SPOOL_SEG_RECORDS 64
#define STATS_SPOOL_SEG_BYTES ((off_t)8 << 20)
#define STATS_SPOOL_BYTE_GUARD (2ULL << 30)
#define STATS_SPOOL_RETRY_SEC 600
#define STATS_SPOOL_RAM_FALLBACK_SEC (6 * 3600)
/* Largest record append accepts; a larger frame found on disk is counted bad. */
#define STATS_SPOOL_RECORD_MAX ((size_t)64 << 20)

/* Syscalls the spool makes through replaceable hooks (tests count them). A NULL member uses
 * the libc call of the same name; clock_fn is called with CLOCK_MONOTONIC. */
struct stats_spool_ops {
  ssize_t (*writev_fn)(int fd, const struct iovec *iov, int iovcnt);
  int (*sync_file_range_fn)(int fd, off64_t off, off64_t len, unsigned int flags);
  int (*fadvise_fn)(int fd, off_t off, off_t len, int advice);
  int (*fdatasync_fn)(int fd);
  int (*clock_fn)(clockid_t clk, struct timespec *ts);
};

struct stats_spool_config {
  const char *dir;                   /* dumpfile directory (need not exist yet) */
  long record_cap;                   /* unsent records kept; <= 0: byte guard only */
  unsigned long long byte_guard;     /* 0: STATS_SPOOL_BYTE_GUARD */
  const struct stats_spool_ops *ops; /* NULL: libc */
};

/* Hourly status tokens spooled= spool_bytes= spool_dropped= spool_fallback= spool_bad=. */
struct stats_spool_counters {
  unsigned long spooled;    /* unsent records on disk */
  unsigned long long bytes; /* bytes of segment and legacy files */
  unsigned long dropped;    /* unsent records dropped by the cap or the byte guard (total) */
  int fallback;             /* 1 while appends fail */
  unsigned long bad;        /* malformed records skipped (total) */
};

/* Records returned by stats_spool_next_batch(): `count` payloads concatenated in `data`
 * (NUL-terminated, owned by the spool, valid until the next spool call). `data` holds cap bytes,
 * at least len + 1 + SPOOL_HEADROOM_MARK_MAX, so the sender may append the send-time `%spool`
 * line in place. A `$` record is always alone in its batch (is_schema 1). The other fields say
 * where the batch lies, for stats_spool_mark_sent() and stats_spool_commit(); they stay valid
 * after data does. */
struct stats_spool_batch {
  char *data;
  size_t len;
  size_t cap;
  int count;
  int is_schema;
  int pending;           /* the `$` of a dropped segment, not a file range */
  unsigned long long id; /* the file (or pending record) it came from */
  off_t start;           /* file range, malformed records skipped before it included */
  off_t end;
  long sent;         /* valid records of the file before end */
  unsigned long bad; /* malformed records skipped since the previous batch */
};

struct stats_spool;

/* Index the directory: legacy files, segments and the cursor. A missing or corrupt cursor
 * restarts at offset 0 of the oldest file (logged once). Returns NULL only when out of memory
 * or cfg/dir is NULL; an unreadable directory yields an empty spool whose appends fail. */
struct stats_spool *stats_spool_open(const struct stats_spool_config *cfg);

/* Append one record (0 < len <= STATS_SPOOL_RECORD_MAX; a longer one returns -EFBIG and does
 * not enter fallback). Returns 0, or -errno when the record is not on disk and the caller must
 * keep it in RAM. Applies retention after a successful write. */
int stats_spool_append(struct stats_spool *sp, const char *data, size_t len);

/* Bytes one record of len payload bytes takes in a segment, its "#spool <len>\n" frame included. */
size_t stats_spool_record_bytes(size_t len);

/* Once per sample tick, after that tick's appends: drop the page cache of the range written
 * before the previous call. */
void stats_spool_tick(struct stats_spool *sp);

/* Read the oldest records not yet published, at the read position: at most max_records (>= 1)
 * and, past the first record, at most max_bytes of payload; the pending `$` comes first. Never
 * spans two files. Returns the record count, 0 when nothing is left to read, or -errno on a read
 * error. Reading again without stats_spool_mark_sent() returns the same records. */
int stats_spool_next_batch(struct stats_spool *sp, int max_records, size_t max_bytes,
                           struct stats_spool_batch *b);

/* The batch just read was published: move the read position past it. */
void stats_spool_mark_sent(struct stats_spool *sp, const struct stats_spool_batch *b);

/* The broker acked b (batches are committed in the order they were read): advance the cursor to
 * its end, drop its page cache, and unlink files that are fully sent (closing the writer when the
 * spool drains). Returns 0, -EINVAL for NULL, or -ESTALE when retention dropped its file or it
 * was already committed. */
int stats_spool_commit(struct stats_spool *sp, const struct stats_spool_batch *b);

/* Put the read position back on the cursor: batches published and not acked are read again. */
void stats_spool_rewind(struct stats_spool *sp);

/* Persist the cursor (tmp file + rename, no fsync) when it moved; removes it when the spool is
 * empty. Call once per send tick. Returns 0 or -errno. */
int stats_spool_save_cursor(struct stats_spool *sp);

void stats_spool_get_counters(const struct stats_spool *sp, struct stats_spool_counters *c);

/* 1 when nothing is unsent, no `$` is pending and no segment is open for writing. */
int stats_spool_empty(const struct stats_spool *sp);

/* fdatasync and close the open segment, save the cursor, free. Returns 0 or the first -errno.
 * NULL is a no-op. */
int stats_spool_close(struct stats_spool *sp);

#endif

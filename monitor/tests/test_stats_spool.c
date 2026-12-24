/* Unit tests for the disk spool (stats_spool.c): framing, rotation, cursor, retention, byte
 * guard, pending `$`, legacy dumpfile adoption, malformed records, write failure fallback and
 * the page-cache calls. Fixtures live under $TMPDIR. */
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "spool_headroom.h"
#include "stats_spool.h"
#include "test_rm_tree.h"
#include "test_stats_spool_stubs.h"

#define SCHEMA_A                                                                                   \
  "$hpcperfstats 3.1\n$hostname n1\n!host_cpu user,E idle,E\n\n1.000000 - n1\n"                    \
  "host_cpu 0 1 2\n"
#define SCHEMA_B                                                                                   \
  "$hpcperfstats 3.1\n$hostname n1\n!host_cpu user,E idle,E,U=x\n\n2.000000 - n1\n"                \
  "host_cpu 0 3 4\n"

static char g_dir[256];

static void fixture_dir(void)
{
  const char *tmp = getenv("TMPDIR");

  snprintf(g_dir, sizeof(g_dir), "%s/test_stats_spool.XXXXXX",
           tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp");
  assert(mkdtemp(g_dir) != NULL);
  spool_stub_reset();
}

static void fixture_done(void)
{
  assert(test_rm_tree(g_dir) == 0);
}

static struct stats_spool *open_spool(long cap, unsigned long long guard)
{
  struct stats_spool_config cfg = {
      .dir = g_dir, .record_cap = cap, .byte_guard = guard, .ops = &spool_stub_ops};
  struct stats_spool *sp = stats_spool_open(&cfg);

  assert(sp != NULL);
  return sp;
}

/* A sample payload as stats_buffer_collect builds it: leading "\n", header, rows. */
static size_t make_sample(char *buf, size_t cap, int idx, size_t pad)
{
  int n = snprintf(buf, cap, "\n%d.000000 - n1\nhost_cpu 0 %d\n", idx, idx);

  assert(n > 0 && (size_t)n + pad < cap);
  memset(buf + n, 'x', pad);
  if (pad > 0)
    buf[n + pad - 1] = '\n';
  buf[n + pad] = '\0';
  return (size_t)n + pad;
}

static void append_sample(struct stats_spool *sp, int idx)
{
  char buf[128];
  size_t len = make_sample(buf, sizeof(buf), idx, 0);

  assert(stats_spool_append(sp, buf, len) == 0);
}

static void write_file(const char *name, const char *text)
{
  char path[600];
  FILE *f;

  snprintf(path, sizeof(path), "%s/%s", g_dir, name);
  f = fopen(path, "w");
  assert(f != NULL);
  assert(fputs(text, f) >= 0);
  assert(fclose(f) == 0);
}

static int file_exists(const char *name)
{
  char path[600];

  snprintf(path, sizeof(path), "%s/%s", g_dir, name);
  return access(path, F_OK) == 0;
}

static int count_segments(void)
{
  DIR *d = opendir(g_dir);
  const struct dirent *de;
  int n = 0;

  assert(d != NULL);
  while ((de = readdir(d)) != NULL)
    n += strncmp(de->d_name, "spool-", 6) == 0;
  assert(closedir(d) == 0);
  return n;
}

/* Index of the single sample in a one-record batch. */
static int batch_index(const struct stats_spool_batch *b)
{
  int idx = -1;

  assert(b->count == 1 && !b->is_schema);
  assert(sscanf(b->data, "\n%d.000000 - n1\n", &idx) == 1);
  return idx;
}

static int next_index(struct stats_spool *sp)
{
  struct stats_spool_batch b;
  int idx;

  assert(stats_spool_next_batch(sp, 1, 0, &b) == 1);
  idx = batch_index(&b);
  assert(stats_spool_commit(sp, &b) == 0);
  return idx;
}

static unsigned long spooled(const struct stats_spool *sp)
{
  struct stats_spool_counters c;

  stats_spool_get_counters(sp, &c);
  return c.spooled;
}

static void test_dollar_framing_round_trips_whole_record(void)
{
  struct stats_spool *sp;
  struct stats_spool_batch b;
  char buf[128], path[300], raw[512], expect[64];
  size_t len;
  int fd;
  ssize_t n;

  fixture_dir();
  sp = open_spool(100, 0);
  assert(stats_spool_append(sp, SCHEMA_A, strlen(SCHEMA_A)) == 0);
  len = make_sample(buf, sizeof(buf), 7, 0);
  assert(stats_spool_append(sp, buf, len) == 0);

  snprintf(path, sizeof(path), "%s/spool-0000000000000001.sfs", g_dir);
  fd = open(path, O_RDONLY);
  assert(fd >= 0);
  n = read(fd, raw, sizeof(raw) - 1);
  assert(close(fd) == 0 && n > 0);
  raw[n] = '\0';
  snprintf(expect, sizeof(expect), "#spool %zu\n", strlen(SCHEMA_A));
  assert(strncmp(raw, expect, strlen(expect)) == 0);
  assert(memcmp(raw + strlen(expect), SCHEMA_A, strlen(SCHEMA_A)) == 0);
  /* stats_spool_record_bytes is what the segment grows by per record. */
  assert((size_t)n == stats_spool_record_bytes(strlen(SCHEMA_A)) + stats_spool_record_bytes(len));

  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1);
  assert(b.is_schema == 1 && b.len == strlen(SCHEMA_A) && strcmp(b.data, SCHEMA_A) == 0);
  /* Every batch leaves room for the send-time `%spool` line after its NUL. */
  assert(b.cap >= b.len + 1 + SPOOL_HEADROOM_MARK_MAX);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1);
  assert(!b.is_schema && b.len == len && memcmp(b.data, buf, len) == 0);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(stats_spool_commit(sp, &b) == -ESTALE);
  assert(stats_spool_empty(sp) && count_segments() == 0);

  /* A `$` behind samples ends their batch and is sent alone. */
  assert(stats_spool_append(sp, buf, len) == 0);
  assert(stats_spool_append(sp, SCHEMA_A, strlen(SCHEMA_A)) == 0);
  assert(stats_spool_append(sp, buf, len) == 0);
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1);
  assert(!b.is_schema && b.len == len);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1);
  assert(b.is_schema && strcmp(b.data, SCHEMA_A) == 0);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1 && !b.is_schema);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_rotation_at_64_records_keeps_order(void)
{
  struct stats_spool *sp;
  struct stats_spool_batch b;
  int i, total = 0, batches = 0;

  fixture_dir();
  sp = open_spool(1000, 0);
  for (i = 0; i < 150; i++)
    append_sample(sp, i);
  assert(count_segments() == 3);
  assert(spooled(sp) == 150);
  /* Batches never span segments: 64 = 6 x 10 + 4. */
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 10);
  assert(stats_spool_commit(sp, &b) == 0);
  total = 10;
  while (total < 64) {
    assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) > 0);
    total += b.count;
    batches++;
    assert(stats_spool_commit(sp, &b) == 0);
  }
  assert(total == 64 && batches == 6 && count_segments() == 2);
  for (i = 64; i < 150; i++)
    assert(next_index(sp) == i);
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 0);
  assert(stats_spool_empty(sp) && count_segments() == 0);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_rotation_at_8_mib_keeps_order(void)
{
  enum { pad = 1 << 20 };
  struct stats_spool *sp;
  char *buf = malloc(pad + 128);
  struct stat st;
  char path[600];
  int i;

  assert(buf != NULL);
  fixture_dir();
  sp = open_spool(1000, 0);
  for (i = 0; i < 9; i++) {
    size_t len = make_sample(buf, pad + 128, i, pad);

    assert(stats_spool_append(sp, buf, len) == 0);
  }
  assert(count_segments() == 2);
  snprintf(path, sizeof(path), "%s/spool-0000000000000001.sfs", g_dir);
  assert(stat(path, &st) == 0 && st.st_size >= STATS_SPOOL_SEG_BYTES);
  assert(st.st_size < STATS_SPOOL_SEG_BYTES + pad + 128);
  for (i = 0; i < 9; i++)
    assert(next_index(sp) == i);
  assert(stats_spool_empty(sp));
  assert(stats_spool_close(sp) == 0);
  free(buf);
  fixture_done();
}

static void test_cursor_survives_reopen(void)
{
  struct stats_spool *sp;
  struct stats_spool_batch b;
  int i;

  fixture_dir();
  sp = open_spool(1000, 0);
  for (i = 0; i < 10; i++)
    append_sample(sp, i);
  assert(stats_spool_next_batch(sp, 3, 1 << 20, &b) == 3);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(stats_spool_save_cursor(sp) == 0);
  assert(file_exists("spool.cursor"));
  assert(stats_spool_close(sp) == 0);

  sp = open_spool(1000, 0);
  assert(spooled(sp) == 7);
  assert(next_index(sp) == 3);
  for (i = 4; i < 10; i++)
    assert(next_index(sp) == i);
  assert(stats_spool_save_cursor(sp) == 0);
  assert(!file_exists("spool.cursor"));
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void reopen_with_cursor(const char *cursor_text)
{
  struct stats_spool *sp;
  int i;

  fixture_dir();
  sp = open_spool(1000, 0);
  for (i = 0; i < 10; i++)
    append_sample(sp, i);
  assert(next_index(sp) == 0 && next_index(sp) == 1);
  assert(stats_spool_save_cursor(sp) == 0);
  assert(stats_spool_close(sp) == 0);
  write_file("spool.cursor", cursor_text);

  sp = open_spool(1000, 0);
  assert(spooled(sp) == 10);
  assert(next_index(sp) == 0);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_corrupt_cursor_restarts_at_offset_0(void)
{
  reopen_with_cursor("garbage\n");
  reopen_with_cursor("file=spool-0000000000000001.sfs offset=5\n");
  reopen_with_cursor("file=spool-0000000000000001.sfs offset=-3\n");
  reopen_with_cursor("file=spool-0000000000000099.sfs offset=0\n");
  /* 76 is the boundary after two 38-byte frames: trailing text still makes it corrupt. */
  reopen_with_cursor("file=spool-0000000000000001.sfs offset=76 junk\n");
  reopen_with_cursor("file=spool-0000000000000001.sfs offset=76\njunk\n");
}

static void test_cursor_ignored_when_legacy_file_precedes_it(void)
{
  struct stats_spool *sp;
  int i;

  fixture_dir();
  sp = open_spool(1000, 0);
  for (i = 0; i < 3; i++)
    append_sample(sp, i);
  assert(next_index(sp) == 0);
  assert(stats_spool_save_cursor(sp) == 0);
  assert(stats_spool_close(sp) == 0);
  /* An older daemon wrote a dumpfile after the cursor was saved: it is unsent. */
  write_file("2026-01-01.sf", "\n50.000000 - n1\nhost_cpu 0 50\n");

  sp = open_spool(1000, 0);
  assert(spooled(sp) == 4);
  assert(next_index(sp) == 50 && !file_exists("2026-01-01.sf"));
  for (i = 0; i < 3; i++)
    assert(next_index(sp) == i);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_stale_cursor_removed_at_open(void)
{
  struct stats_spool *sp;

  fixture_dir();
  write_file("spool.cursor", "file=spool-0000000000000001.sfs offset=38\n");
  sp = open_spool(1000, 0);
  assert(!file_exists("spool.cursor"));
  assert(stats_spool_close(sp) == 0);
  /* The next daemon reuses spool-...01; nothing of it is skipped. */
  sp = open_spool(1000, 0);
  append_sample(sp, 0);
  append_sample(sp, 1);
  assert(stats_spool_close(sp) == 0);
  sp = open_spool(1000, 0);
  assert(next_index(sp) == 0);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_cap_keeps_at_least_cap_and_at_most_cap_plus_64(void)
{
  struct stats_spool_counters c;
  struct stats_spool *sp;
  int i, first;

  fixture_dir();
  sp = open_spool(100, 0);
  for (i = 0; i < 300; i++) {
    append_sample(sp, i);
    stats_spool_get_counters(sp, &c);
    assert(c.spooled >= (unsigned long)(i + 1 < 100 ? i + 1 : 100));
    assert(c.spooled <= 100 + STATS_SPOOL_SEG_RECORDS);
    assert(c.dropped == (unsigned long)(i + 1) - c.spooled);
  }
  stats_spool_get_counters(sp, &c);
  assert(c.dropped > 0);
  first = next_index(sp);
  assert(first == 300 - (int)c.spooled);
  for (i = first + 1; i < 300; i++)
    assert(next_index(sp) == i);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_byte_guard_bounds_files(void)
{
  enum { pad = 20 << 10 };
  const unsigned long long guard = 3ULL << 20;
  struct stats_spool_counters c;
  struct stats_spool *sp;
  char *buf = malloc(pad + 128);
  int i;

  assert(STATS_SPOOL_BYTE_GUARD == 2ULL << 30);
  assert(buf != NULL);
  fixture_dir();
  sp = open_spool(-1, guard);
  for (i = 0; i < 400; i++) {
    size_t len = make_sample(buf, pad + 128, i, pad);

    assert(stats_spool_append(sp, buf, len) == 0);
    stats_spool_get_counters(sp, &c);
    assert(c.bytes <= guard);
  }
  assert(c.dropped > 0 && c.dropped == 400 - c.spooled);
  assert(stats_spool_close(sp) == 0);
  fixture_done();

  /* byte_guard 0 means the default guard: 400 small records are all kept. */
  fixture_dir();
  sp = open_spool(-1, 0);
  for (i = 0; i < 400; i++)
    append_sample(sp, i);
  stats_spool_get_counters(sp, &c);
  assert(c.spooled == 400 && c.dropped == 0);
  assert(stats_spool_close(sp) == 0);
  free(buf);
  fixture_done();
}

static void test_pending_schema_sent_before_next_record(void)
{
  struct stats_spool_counters c;
  struct stats_spool *sp;
  struct stats_spool_batch b;
  int i;

  fixture_dir();
  sp = open_spool(100, 0);
  assert(stats_spool_append(sp, SCHEMA_A, strlen(SCHEMA_A)) == 0);
  for (i = 0; i < 30; i++)
    append_sample(sp, i);
  assert(stats_spool_append(sp, SCHEMA_B, strlen(SCHEMA_B)) == 0);
  for (i = 30; i < 162; i++)
    append_sample(sp, i);
  /* The first segment (both `$` records and samples 0..61) held 64 records and was dropped. */
  stats_spool_get_counters(sp, &c);
  assert(c.dropped == 64 && c.spooled == 100);
  assert(!stats_spool_empty(sp));

  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1);
  assert(b.is_schema && strcmp(b.data, SCHEMA_B) == 0);
  assert(b.cap == b.len + 1 + SPOOL_HEADROOM_MARK_MAX);
  b.data[b.cap - 1] = '\0'; /* the room is the batch's own memory */
  /* Unsent, it comes back on the next call. */
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1);
  assert(b.is_schema && strcmp(b.data, SCHEMA_B) == 0);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(next_index(sp) == 62);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

#define LEGACY_S1 "\n10.000000 - n1\nhost_cpu 0 1\n% begin 42\n"
#define LEGACY_S2 "\n11.000000 - n1\nhost_cpu 0 2\n"
#define LEGACY_S3 "\n12.000000 - n1\nhost_cpu 0 3\n"

static void expect_batch(struct stats_spool *sp, const char *payload, int is_schema)
{
  struct stats_spool_batch b;

  assert(stats_spool_next_batch(sp, 1, 0, &b) == 1);
  assert(b.is_schema == is_schema && b.len == strlen(payload));
  assert(strcmp(b.data, payload) == 0);
  assert(stats_spool_commit(sp, &b) == 0);
}

static void test_legacy_adoption_keeps_dollar_whole_and_readds_newline(void)
{
  struct stats_spool_counters c;
  struct stats_spool *sp;
  char sample[128];

  fixture_dir();
  sp = open_spool(1000, 0);
  make_sample(sample, sizeof(sample), 99, 0);
  assert(stats_spool_append(sp, sample, strlen(sample)) == 0);
  assert(stats_spool_close(sp) == 0);
  /* The old dump path wrote sf_data back to back; a malformed record sits in the middle. */
  write_file("2026-01-01.sf", SCHEMA_A LEGACY_S1 "\nnot a header\nhost_cpu 0 9\n" LEGACY_S2);
  write_file("2026-01-02.sf", "\n" LEGACY_S3 "\n\n");
  write_file("notes.sf", "\n1.0 - n1\n");

  sp = open_spool(1000, 0);
  stats_spool_get_counters(sp, &c);
  assert(c.spooled == 5 && c.bad == 0);
  expect_batch(sp, SCHEMA_A, 1);
  expect_batch(sp, LEGACY_S1, 0);
  assert(file_exists("2026-01-01.sf"));
  expect_batch(sp, LEGACY_S2, 0);
  assert(!file_exists("2026-01-01.sf"));
  stats_spool_get_counters(sp, &c);
  assert(c.bad == 1);
  expect_batch(sp, LEGACY_S3, 0);
  assert(!file_exists("2026-01-02.sf"));
  expect_batch(sp, sample, 0);
  assert(stats_spool_empty(sp) && file_exists("notes.sf"));
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_malformed_frame_counted(void)
{
  struct stats_spool_counters c;
  struct stats_spool *sp;
  char sample[128], text[512];

  fixture_dir();
  make_sample(sample, sizeof(sample), 5, 0);
  snprintf(text, sizeof(text), "#spool %zu\n%s#spool zz\n\n6.000000 - n1\n", strlen(sample),
           sample);
  write_file("spool-0000000000000004.sfs", text);
  sp = open_spool(1000, 0);
  stats_spool_get_counters(sp, &c);
  assert(c.bad == 1 && c.spooled == 1);
  assert(next_index(sp) == 5);
  assert(stats_spool_empty(sp) && count_segments() == 0);
  /* New segments continue after the highest sequence on disk. */
  append_sample(sp, 7);
  assert(file_exists("spool-0000000000000005.sfs"));
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_enospc_fallback_and_retry_after_600s(void)
{
  struct stats_spool_counters c;
  struct stats_spool *sp;
  char sample[128];
  size_t len;
  int writes;

  fixture_dir();
  sp = open_spool(1000, 0);
  len = make_sample(sample, sizeof(sample), 1, 0);
  g_spool_stub.fault_errno = ENOSPC;
  g_spool_stub.now = 1000;
  assert(stats_spool_append(sp, sample, len) == -ENOSPC);
  stats_spool_get_counters(sp, &c);
  assert(c.fallback == 1 && c.spooled == 0);
  assert(count_segments() == 0);

  g_spool_stub.fault_errno = 0;
  writes = g_spool_stub.n_sync;
  g_spool_stub.now = 1000 + STATS_SPOOL_RETRY_SEC - 1;
  assert(stats_spool_append(sp, sample, len) == -ENOSPC);
  assert(g_spool_stub.n_sync == writes && count_segments() == 0);

  g_spool_stub.now = 1000 + STATS_SPOOL_RETRY_SEC;
  assert(stats_spool_append(sp, sample, len) == 0);
  stats_spool_get_counters(sp, &c);
  assert(c.fallback == 0 && c.spooled == 1 && g_spool_stub.n_sync == writes + 1);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static int fadvise_calls(int fd, long long off, long long len)
{
  int n = 0;

  for (int i = 0; i < g_spool_stub.n_fadvise; i++) {
    const struct spool_stub_call *f = &g_spool_stub.fadvise[i];

    n += f->fd == fd && f->off == off && f->len == len && f->arg == POSIX_FADV_DONTNEED;
  }
  return n;
}

static void test_sync_file_range_and_fadvise_go_through_stubs(void)
{
  struct stats_spool *sp;
  struct stats_spool_batch b;
  char sample[128];
  long long frame;
  size_t len;
  int wfd, i, before;

  fixture_dir();
  sp = open_spool(1000, 0);
  len = make_sample(sample, sizeof(sample), 1, 0);
  frame = (long long)(strlen("#spool ") + 3 + len); /* "#spool NN\n" */
  assert(len >= 10 && len < 100);
  assert(stats_spool_append(sp, sample, len) == 0);
  assert(g_spool_stub.n_sync == 1 && g_spool_stub.sync[0].off == 0);
  assert(g_spool_stub.sync[0].len == frame && g_spool_stub.sync[0].arg == SYNC_FILE_RANGE_WRITE);
  wfd = g_spool_stub.sync[0].fd;
  stats_spool_tick(sp);
  assert(g_spool_stub.n_fadvise == 0);
  assert(stats_spool_append(sp, sample, len) == 0);
  assert(g_spool_stub.n_sync == 2 && g_spool_stub.sync[1].off == frame);
  stats_spool_tick(sp);
  assert(g_spool_stub.n_fadvise == 1 && fadvise_calls(wfd, 0, frame) == 1);
  stats_spool_tick(sp);
  assert(g_spool_stub.n_fadvise == 2 && fadvise_calls(wfd, frame, frame) == 1);

  for (i = 2; i < STATS_SPOOL_SEG_RECORDS; i++)
    assert(stats_spool_append(sp, sample, len) == 0);
  before = fadvise_calls(wfd, 0, 0);
  assert(stats_spool_append(sp, sample, len) == 0);
  assert(fadvise_calls(wfd, 0, 0) == before + 1);

  /* Reads drop each consumed range; a drained file is dropped whole before its unlink. */
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 10);
  assert(stats_spool_commit(sp, &b) == 0);
  assert(g_spool_stub.fadvise[g_spool_stub.n_fadvise - 1].off == 0);
  assert(g_spool_stub.fadvise[g_spool_stub.n_fadvise - 1].len == 10 * frame);
  while (count_segments() == 2) {
    assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) > 0);
    before = g_spool_stub.n_fadvise;
    assert(stats_spool_commit(sp, &b) == 0);
  }
  assert(g_spool_stub.n_fadvise == before + 2);
  assert(g_spool_stub.fadvise[before + 1].off == 0 && g_spool_stub.fadvise[before + 1].len == 0);

  assert(g_spool_stub.n_fdatasync == 0);
  assert(stats_spool_close(sp) == 0);
  assert(g_spool_stub.n_fdatasync == 1);
  fixture_done();
}

/* The read position runs ahead of the cursor by the published batches: they are not read again,
 * stay unsent until committed in order (across files too), and come back after a rewind. */
static void test_read_position_ahead_of_cursor(void)
{
  struct stats_spool_batch a, b, c;
  struct stats_spool *sp;
  int i;

  fixture_dir();
  sp = open_spool(1000, 0);
  for (i = 0; i < 70; i++)
    append_sample(sp, i);
  assert(count_segments() == 2);
  assert(stats_spool_next_batch(sp, 1, 0, &a) == 1 && batch_index(&a) == 0);
  assert(stats_spool_next_batch(sp, 1, 0, &a) == 1 && batch_index(&a) == 0);
  stats_spool_mark_sent(sp, &a);
  assert(stats_spool_next_batch(sp, 1, 0, &b) == 1 && batch_index(&b) == 1);
  stats_spool_mark_sent(sp, &b);
  assert(spooled(sp) == 70);

  stats_spool_rewind(sp);
  assert(stats_spool_next_batch(sp, 1, 0, &a) == 1 && batch_index(&a) == 0);
  stats_spool_mark_sent(sp, &a);
  /* Read the rest of the first file and the head of the second; commit oldest first. */
  assert(stats_spool_next_batch(sp, 63, 1 << 20, &b) == 63);
  stats_spool_mark_sent(sp, &b);
  assert(stats_spool_next_batch(sp, 1, 0, &c) == 1 && batch_index(&c) == 64);
  stats_spool_mark_sent(sp, &c);
  assert(stats_spool_commit(sp, &a) == 0 && spooled(sp) == 69);
  assert(stats_spool_commit(sp, &a) == -ESTALE);
  assert(stats_spool_commit(sp, &b) == 0 && spooled(sp) == 6);
  assert(stats_spool_commit(sp, &c) == 0 && spooled(sp) == 5);
  assert(count_segments() == 1);
  assert(next_index(sp) == 65);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

/* A published pending `$` is not read again; a rewind or a commit decides its fate. */
static void test_pending_schema_read_once_until_rewind(void)
{
  struct stats_spool_batch b, p;
  struct stats_spool *sp;
  int i;

  fixture_dir();
  sp = open_spool(64, 0);
  assert(stats_spool_append(sp, SCHEMA_A, strlen(SCHEMA_A)) == 0);
  for (i = 0; i < 130; i++)
    append_sample(sp, i);
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &p) == 1 && p.pending && p.is_schema);
  stats_spool_mark_sent(sp, &p);
  assert(stats_spool_next_batch(sp, 1, 0, &b) == 1 && !b.pending && !b.is_schema);
  stats_spool_rewind(sp);
  assert(stats_spool_next_batch(sp, 10, 1 << 20, &b) == 1 && b.pending);
  stats_spool_mark_sent(sp, &b);
  assert(stats_spool_commit(sp, &p) == 0);
  assert(stats_spool_commit(sp, &p) == -ESTALE);
  assert(stats_spool_next_batch(sp, 1, 0, &b) == 1 && !b.pending);
  assert(stats_spool_close(sp) == 0);
  fixture_done();
}

static void test_null_and_invalid_arguments(void)
{
  struct stats_spool_config cfg = {0};
  struct stats_spool_counters c;
  struct stats_spool_batch b;
  struct stats_spool *sp;

  assert(stats_spool_open(NULL) == NULL);
  assert(stats_spool_open(&cfg) == NULL);
  assert(stats_spool_append(NULL, "x", 1) == -EINVAL);
  assert(stats_spool_next_batch(NULL, 1, 0, &b) == -EINVAL);
  assert(stats_spool_commit(NULL, &b) == -EINVAL);
  assert(stats_spool_close(NULL) == 0);
  stats_spool_get_counters(NULL, &c);
  assert(c.spooled == 0 && c.fallback == 0);

  /* A missing directory: open succeeds, appends fail into fallback. */
  fixture_dir();
  assert(test_rm_tree(g_dir) == 0);
  sp = open_spool(10, 0);
  assert(stats_spool_empty(sp));
  assert(stats_spool_append(sp, "\n1.0 - n1\n", 10) == -ENOENT);
  assert(stats_spool_append(sp, "", 0) == -EINVAL);
  assert(stats_spool_append(sp, "x", STATS_SPOOL_RECORD_MAX + 1) == -EFBIG);
  assert(stats_spool_next_batch(sp, 0, 0, &b) == -EINVAL);
  assert(stats_spool_next_batch(sp, 1, 0, &b) == 0);
  assert(stats_spool_close(sp) == 0);
}

int main(void)
{
  test_dollar_framing_round_trips_whole_record();
  test_rotation_at_64_records_keeps_order();
  test_rotation_at_8_mib_keeps_order();
  test_cursor_survives_reopen();
  test_corrupt_cursor_restarts_at_offset_0();
  test_cursor_ignored_when_legacy_file_precedes_it();
  test_stale_cursor_removed_at_open();
  test_cap_keeps_at_least_cap_and_at_most_cap_plus_64();
  test_byte_guard_bounds_files();
  test_pending_schema_sent_before_next_record();
  test_legacy_adoption_keeps_dollar_whole_and_readds_newline();
  test_malformed_frame_counted();
  test_enospc_fallback_and_retry_after_600s();
  test_sync_file_range_and_fadvise_go_through_stubs();
  test_read_position_ahead_of_cursor();
  test_pending_schema_read_once_until_rewind();
  test_null_and_invalid_arguments();
  puts("test_stats_spool: ok");
  return 0;
}

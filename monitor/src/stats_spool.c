/* Disk spool for unsent samples: framed segments, cursor, retention, legacy dumpfile adoption
 * and page-cache release (see stats_spool.h). */
#include "stats_spool.h"

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "monitor_log.h"
#include "monitor_release_log.h"
#include "spool_headroom.h"
#include "stats_sentinel_debug.h"

#define SPOOL_NAME_MAX 32
#define SPOOL_SEG_PATTERN "spool-dddddddddddddddd.sfs"
#define SPOOL_LEGACY_PATTERN "dddd-dd-dd.sf"
#define SPOOL_SEQ_OFFSET 6 /* strlen("spool-") */
#define SPOOL_CURSOR "spool.cursor"
#define SPOOL_CURSOR_TMP "spool.cursor.tmp"
#define SPOOL_FRAME_TAG "#spool "
#define SPOOL_FRAME_PEEK 64

enum spool_log {
  SPOOL_LOG_DIR,
  SPOOL_LOG_WRITE,
  SPOOL_LOG_SYNC,
  SPOOL_LOG_FADVISE,
  SPOOL_LOG_READ,
  SPOOL_LOG_CURSOR,
  SPOOL_LOG_UNLINK,
  SPOOL_LOG_BAD,
  SPOOL_LOG_DROP,
  SPOOL_LOG_COUNT
};

#define SPOOL_LOG_ONCE(sp, id, ...)                                                                \
  do {                                                                                             \
    if (monitor_release_log_should_emit(&(sp)->logged[id], monitor_release_log_first_only()))      \
      monitor_log_error(__VA_ARGS__);                                                              \
  } while (0)

struct spool_seg {
  char name[SPOOL_NAME_MAX];
  unsigned long long id; /* unique in the process, so a batch of a reopened spool never matches */
  int legacy;
  long records;      /* valid records */
  off_t bytes;       /* readable length */
  off_t last_schema; /* offset of the newest `$` record, -1 if none */
};

/* Read side of one file: frames use fd with pread, legacy files the stdio stream on fd. */
struct spool_src {
  int fd;
  FILE *fp;
};

struct spool_rec {
  off_t start;
  off_t end;
  int is_schema;
  int bad;
};

struct stats_spool {
  int dirfd;
  char *dir;
  long cap;
  unsigned long long guard;
  struct stats_spool_ops ops;
  struct spool_seg *segs; /* oldest first; the writer's segment is the last */
  size_t nsegs;
  size_t segs_cap;
  off_t cur_off; /* cursor offset in segs[0] */
  long cur_sent; /* records of segs[0] before cur_off */
  size_t rd_idx; /* read position: segs[rd_idx] at rd_off, at or after the cursor */
  off_t rd_off;
  long rd_sent;         /* records of segs[rd_idx] before rd_off */
  unsigned long rd_bad; /* malformed records the read position passed, not in a batch yet */
  struct spool_src rd;  /* reader on segs[rd_idx] */
  char *buf;            /* batch payloads */
  size_t buf_cap;
  char *line; /* legacy getline buffer */
  size_t line_cap;
  char *pending; /* `$` of a dropped segment, sent before the next record */
  size_t pending_len;
  unsigned long long pending_id;
  int pending_sent; /* published, awaiting the ack */
  int cursor_dirty;
  int wfd;
  unsigned long long next_seq;
  off_t wb_prev_off; /* written before the previous tick, dropped on the next */
  off_t wb_prev_len;
  off_t wb_cur_off; /* written since the previous tick */
  off_t wb_cur_len;
  int fallback;
  int fail_err;
  time_t fail_sec;
  unsigned long dropped;
  unsigned long bad;
  int logged[SPOOL_LOG_COUNT];
};

static unsigned long long spool_next_id;

static int spool_err(void)
{
  return errno != 0 ? -errno : -EIO;
}

/* `d` in the pattern matches one decimal digit, every other byte itself. */
static int spool_name_match(const char *name, const char *pattern)
{
  size_t i;

  for (i = 0; pattern[i] != '\0'; i++) {
    if (pattern[i] == 'd' ? !isdigit((unsigned char)name[i]) : name[i] != pattern[i])
      return 0;
  }
  return name[i] == '\0';
}

/* Legacy files sort before segments; names of each kind sort by their fixed-width digits. */
static int spool_seg_cmp(const void *a, const void *b)
{
  const struct spool_seg *x = a;
  const struct spool_seg *y = b;

  if (x->legacy != y->legacy)
    return y->legacy - x->legacy;
  return strcmp(x->name, y->name);
}

static int spool_text_is_schema(const char *p, size_t len)
{
  while (len > 0 && isspace((unsigned char)*p)) {
    p++;
    len--;
  }
  return len > 0 && *p == '$';
}

/* "<timestamp> <jobid> <host> ...": the header line that opens a sample record. */
static int spool_header_ok(const char *line)
{
  char host[2];

  return sscanf(line, "%*f %*s %1s", host) == 1;
}

static time_t spool_now(const struct stats_spool *sp)
{
  struct timespec ts;

  return sp->ops.clock_fn(CLOCK_MONOTONIC, &ts) == 0 ? ts.tv_sec : (time_t)-1;
}

static void spool_fadvise(struct stats_spool *sp, int fd, off_t off, off_t len)
{
  int rc = sp->ops.fadvise_fn(fd, off, len, POSIX_FADV_DONTNEED);

  if (rc != 0)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_FADVISE, "spool: posix_fadvise failed: %s\n", strerror(rc));
}

/* Grow the batch buffer to need bytes plus room for the send-time `%spool` line. */
static int spool_reserve(struct stats_spool *sp, size_t need)
{
  size_t cap = sp->buf_cap != 0 ? sp->buf_cap : 4096;
  char *grown;

  need += SPOOL_HEADROOM_MARK_MAX;
  if (need <= sp->buf_cap)
    return 0;
  while (cap < need)
    cap *= 2;
  grown = realloc(sp->buf, cap);
  if (grown == NULL)
    return -ENOMEM;
  sp->buf = grown;
  sp->buf_cap = cap;
  return 0;
}

static int spool_put(struct stats_spool *sp, size_t *len, const char *s, size_t n)
{
  if (spool_reserve(sp, *len + n + 1) < 0)
    return -ENOMEM;
  memcpy(sp->buf + *len, s, n);
  *len += n;
  sp->buf[*len] = '\0';
  return 0;
}

static void spool_release_buffers(struct stats_spool *sp)
{
  free(sp->buf);
  free(sp->line);
  sp->buf = NULL;
  sp->line = NULL;
  sp->buf_cap = 0;
  sp->line_cap = 0;
}

static int spool_src_open(struct stats_spool *sp, const struct spool_seg *seg,
                          struct spool_src *src)
{
  int rc;

  src->fp = NULL;
  src->fd = openat(sp->dirfd, seg->name, O_RDONLY | O_CLOEXEC);
  if (src->fd < 0)
    return spool_err();
  if (seg->legacy && (src->fp = fdopen(src->fd, "r")) == NULL) {
    rc = spool_err();
    close(src->fd);
    src->fd = -1;
    return rc;
  }
  return 0;
}

/* Drops the file's page cache before closing. */
static void spool_src_close(struct stats_spool *sp, struct spool_src *src)
{
  int rc;

  if (src->fd < 0)
    return;
  spool_fadvise(sp, src->fd, 0, 0);
  rc = src->fp != NULL ? fclose(src->fp) : close(src->fd);
  if (rc != 0)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_READ, "spool: close failed: %s\n", strerror(errno));
  src->fd = -1;
  src->fp = NULL;
}

static int spool_pread_all(int fd, char *dst, size_t len, off_t off)
{
  while (len > 0) {
    ssize_t n = pread(fd, dst, len, off);

    if (n < 0 && errno == EINTR)
      continue;
    if (n <= 0)
      return n < 0 ? spool_err() : -EIO;
    dst += n;
    len -= (size_t)n;
    off += n;
  }
  return 0;
}

/* One "#spool <bytes>\n" frame at off. A frame that does not parse or runs past limit is bad
 * and ends at limit. With len, the payload is appended to sp->buf at *len. */
static int spool_read_frame(struct stats_spool *sp, int fd, off_t off, off_t limit,
                            struct spool_rec *r, size_t *len)
{
  const size_t tag = sizeof(SPOOL_FRAME_TAG) - 1;
  char peek[SPOOL_FRAME_PEEK + 1];
  size_t want = limit - off < SPOOL_FRAME_PEEK ? (size_t)(limit - off) : SPOOL_FRAME_PEEK;
  ssize_t n = pread(fd, peek, want, off);
  unsigned long long plen;
  char *nl, *end;
  size_t hlen;

  if (n < 0)
    return spool_err();
  peek[n] = '\0';
  *r = (struct spool_rec){.start = off, .end = limit, .bad = 1};
  nl = memchr(peek, '\n', (size_t)n);
  if (nl == NULL || strncmp(peek, SPOOL_FRAME_TAG, tag) != 0 || !isdigit((unsigned char)peek[tag]))
    return 1;
  errno = 0;
  plen = strtoull(peek + tag, &end, 10);
  hlen = (size_t)(nl + 1 - peek);
  if (end != nl || errno != 0 || plen == 0 || plen > STATS_SPOOL_RECORD_MAX ||
      (off_t)(hlen + plen) > limit - off)
    return 1;
  r->bad = 0;
  r->end = off + (off_t)(hlen + plen);
  r->is_schema = spool_text_is_schema(nl + 1, (size_t)(peek + n - (nl + 1)));
  if (len == NULL)
    return 1;
  if (spool_reserve(sp, *len + plen + 1) < 0)
    return -ENOMEM;
  n = spool_pread_all(fd, sp->buf + *len, plen, off + (off_t)hlen);
  if (n < 0)
    return (int)n;
  r->is_schema = spool_text_is_schema(sp->buf + *len, plen);
  *len += plen;
  sp->buf[*len] = '\0';
  return 1;
}

/* One record of a legacy dumpfile at off (the concatenated sf_data of the old dump path).
 * A blank line followed by a line ends a record unless the record so far holds only
 * `$`/`!`/`#`/`%` lines, so a `$` record stays whole. Non-`$` records get their leading "\n"
 * back. The record ends before the blank line that starts the next one. Returns 1 with a
 * record (r->bad when malformed, its bytes not kept), 0 at end of file, or -errno. */
static int spool_read_legacy(struct stats_spool *sp, FILE *fp, off_t off, struct spool_rec *r,
                             size_t *len)
{
  size_t start = *len;
  off_t pos = off;
  int started = 0, prelude = 1;
  ssize_t n;

  if (fseeko(fp, off, SEEK_SET) != 0)
    return spool_err();
  *r = (struct spool_rec){0};
  while ((n = getline(&sp->line, &sp->line_cap, fp)) > 0) {
    const char c = sp->line[0];

    if (n == 1 && c == '\n' && (!started || !prelude)) {
      if (started)
        break;
      pos += n;
      continue;
    }
    if (!started) {
      started = 1;
      r->start = pos;
      r->is_schema = c == '$';
      r->bad = !r->is_schema && !spool_header_ok(sp->line);
      if (!r->is_schema && spool_put(sp, len, "\n", 1) < 0)
        return -ENOMEM;
    }
    if (c != '\n' && (c == '\0' || strchr("$!#%", c) == NULL))
      prelude = 0;
    if (*len - start + (size_t)n > STATS_SPOOL_RECORD_MAX)
      r->bad = 1;
    else if (spool_put(sp, len, sp->line, (size_t)n) < 0)
      return -ENOMEM;
    pos += n;
  }
  if (n < 0 && ferror(fp))
    return -EIO;
  r->end = pos;
  if (r->is_schema && prelude)
    r->bad = 1;
  if (r->bad)
    *len = start;
  return started;
}

static int spool_read_record(struct stats_spool *sp, const struct spool_seg *seg,
                             const struct spool_src *src, off_t off, struct spool_rec *r,
                             size_t *len)
{
  if (seg->legacy)
    return spool_read_legacy(sp, src->fp, off, r, len);
  return spool_read_frame(sp, src->fd, off, seg->bytes, r, len);
}

static struct spool_seg *spool_push_seg(struct stats_spool *sp, const char *name, int legacy)
{
  struct spool_seg *seg;

  if (sp->nsegs == sp->segs_cap) {
    size_t cap = sp->segs_cap != 0 ? sp->segs_cap * 2 : 16;
    struct spool_seg *grown = realloc(sp->segs, cap * sizeof(*grown));

    if (grown == NULL)
      return NULL;
    sp->segs = grown;
    sp->segs_cap = cap;
  }
  seg = &sp->segs[sp->nsegs++];
  snprintf(seg->name, sizeof(seg->name), "%s", name);
  seg->id = ++spool_next_id;
  seg->legacy = legacy;
  seg->records = 0;
  seg->bytes = 0;
  seg->last_schema = -1;
  return seg;
}

/* Forget segs[i]. A read position on it moves to the end of the file before it (to the start of
 * the next one when i is the head). */
static void spool_remove_seg(struct stats_spool *sp, size_t i)
{
  if (i == sp->rd_idx)
    spool_src_close(sp, &sp->rd);
  memmove(&sp->segs[i], &sp->segs[i + 1], (sp->nsegs - i - 1) * sizeof(*sp->segs));
  sp->nsegs--;
  if (i < sp->rd_idx) {
    sp->rd_idx--;
  } else if (i == sp->rd_idx) {
    sp->rd_idx = i > 0 ? i - 1 : 0;
    sp->rd_off = i > 0 ? sp->segs[i - 1].bytes : 0;
    sp->rd_sent = i > 0 ? sp->segs[i - 1].records : 0;
    sp->rd_bad = i > 0 ? sp->rd_bad : 0;
  }
}

/* Put the read position on the cursor. */
static void spool_read_from_cursor(struct stats_spool *sp)
{
  if (sp->rd_idx != 0)
    spool_src_close(sp, &sp->rd);
  sp->rd_idx = 0;
  sp->rd_off = sp->cur_off;
  sp->rd_sent = sp->cur_sent;
  sp->rd_bad = 0;
}

static unsigned long spool_unsent(const struct stats_spool *sp)
{
  unsigned long n = 0;

  for (size_t i = 0; i < sp->nsegs; i++)
    n += (unsigned long)sp->segs[i].records;
  return sp->nsegs > 0 ? n - (unsigned long)sp->cur_sent : 0;
}

static unsigned long long spool_total_bytes(const struct stats_spool *sp)
{
  unsigned long long n = 0;

  for (size_t i = 0; i < sp->nsegs; i++)
    n += (unsigned long long)sp->segs[i].bytes;
  return n;
}

/* Closing the writer drops the whole segment from the page cache. */
static void spool_close_writer(struct stats_spool *sp)
{
  if (sp->wfd < 0)
    return;
  spool_fadvise(sp, sp->wfd, 0, 0);
  if (close(sp->wfd) != 0)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_WRITE, "spool: close of the open segment failed: %s\n",
                   strerror(errno));
  sp->wfd = -1;
  sp->wb_prev_len = 0;
  sp->wb_cur_len = 0;
}

/* Keep the newest `$` of a dropped segment (one bounded read) for the next batch. */
static void spool_load_pending(struct stats_spool *sp, const struct spool_seg *seg)
{
  struct spool_src src;
  struct spool_rec r;
  size_t len = 0;
  char *copy = NULL;

  if (spool_src_open(sp, seg, &src) == 0) {
    if (spool_read_record(sp, seg, &src, seg->last_schema, &r, &len) == 1 && !r.bad &&
        r.is_schema && (copy = malloc(len + 1 + SPOOL_HEADROOM_MARK_MAX)) != NULL)
      memcpy(copy, sp->buf, len + 1);
    spool_src_close(sp, &src);
  }
  if (copy == NULL) {
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_READ, "spool: cannot read the schema record of %s\n", seg->name);
    return;
  }
  free(sp->pending);
  sp->pending = copy;
  sp->pending_len = len;
  sp->pending_id = ++spool_next_id;
  sp->pending_sent = 0;
}

/* Unlink segs[0], fully sent or (dropped) given up; the writer closes when it was its file. */
static void spool_retire_head(struct stats_spool *sp, int dropped)
{
  const struct spool_seg *seg = &sp->segs[0];

  if (dropped) {
    sp->dropped += (unsigned long)(seg->records - sp->cur_sent);
    if (seg->last_schema >= sp->cur_off)
      spool_load_pending(sp, seg);
  }
  if (sp->nsegs == 1)
    spool_close_writer(sp);
  if (unlinkat(sp->dirfd, seg->name, 0) != 0 && errno != ENOENT)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_UNLINK, "spool: cannot unlink %s: %s\n", seg->name,
                   strerror(errno));
  sp->cur_off = 0;
  sp->cur_sent = 0;
  spool_remove_seg(sp, 0);
  sp->cursor_dirty = 1;
}

/* Retire leading files the cursor has passed; the spool is empty once the last one goes. */
static void spool_settle(struct stats_spool *sp)
{
  while (sp->nsegs > 0 && sp->cur_off >= sp->segs[0].bytes)
    spool_retire_head(sp, 0);
}

/* Drop the oldest file while the others still hold the record cap, or while the files exceed
 * the byte guard. The writer's segment (always the last) is never dropped. */
static void spool_enforce_bounds(struct stats_spool *sp)
{
  while (sp->nsegs > 1) {
    const struct spool_seg *head = &sp->segs[0];
    unsigned long rest = spool_unsent(sp) - (unsigned long)(head->records - sp->cur_sent);

    if (!(sp->cap > 0 && rest >= (unsigned long)sp->cap) && spool_total_bytes(sp) <= sp->guard)
      break;
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_DROP, "spool: retention limit reached, dropping %s\n", head->name);
    spool_retire_head(sp, 1);
  }
}

static int spool_open_dir(struct stats_spool *sp)
{
  sp->dirfd = open(sp->dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
  if (sp->dirfd >= 0)
    return 0;
  SPOOL_LOG_ONCE(sp, SPOOL_LOG_DIR, "spool: cannot open %s: %s\n", sp->dir, strerror(errno));
  return spool_err();
}

static int spool_list(struct stats_spool *sp)
{
  int fd = openat(sp->dirfd, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
  DIR *d = fd >= 0 ? fdopendir(fd) : NULL;
  const struct dirent *de;
  int rc = 0;

  if (d == NULL) {
    rc = spool_err();
    if (fd >= 0)
      close(fd);
    return rc;
  }
  while (rc == 0 && (de = readdir(d)) != NULL) {
    int legacy = spool_name_match(de->d_name, SPOOL_LEGACY_PATTERN);
    unsigned long long seq;

    if (!legacy && !spool_name_match(de->d_name, SPOOL_SEG_PATTERN))
      continue;
    if (!legacy && (seq = strtoull(de->d_name + SPOOL_SEQ_OFFSET, NULL, 10)) >= sp->next_seq)
      sp->next_seq = seq + 1;
    if (spool_push_seg(sp, de->d_name, legacy) == NULL)
      rc = -ENOMEM;
  }
  if (closedir(d) != 0 && rc == 0)
    rc = spool_err();
  qsort(sp->segs, sp->nsegs, sizeof(*sp->segs), spool_seg_cmp);
  return rc;
}

/* Returns 1 with name/off parsed, 0 when there is no cursor, -1 when it is unreadable. */
static int spool_read_cursor(struct stats_spool *sp, char *name, off_t *off)
{
  char text[SPOOL_NAME_MAX + 48];
  int fd = openat(sp->dirfd, SPOOL_CURSOR, O_RDONLY | O_CLOEXEC);
  long long o;
  int used = 0;
  ssize_t n;

  if (fd < 0)
    return errno == ENOENT ? 0 : -1;
  n = read(fd, text, sizeof(text) - 1);
  if (close(fd) != 0 || n <= 0)
    return -1;
  text[n] = '\0';
  if (sscanf(text, "file=%31s offset=%lld%n", name, &o, &used) != 2 || used != n - 1 ||
      text[used] != '\n' || o < 0)
    return -1;
  *off = (off_t)o;
  return 1;
}

/* Index one file. Returns 1 when cursor_off is a record boundary (sets *sent), 0 when not, or
 * -errno. A bad frame ends a segment there (a write cut short); it is counted once. */
static int spool_scan(struct stats_spool *sp, struct spool_seg *seg, off_t cursor_off, long *sent)
{
  struct spool_src src;
  struct spool_rec r;
  struct stat st;
  off_t off = 0;
  int rc, hit = 0;

  if ((rc = spool_src_open(sp, seg, &src)) < 0)
    return rc;
  if (fstat(src.fd, &st) != 0) {
    rc = spool_err();
    spool_src_close(sp, &src);
    return rc;
  }
  for (seg->bytes = st.st_size;; off = r.end) {
    size_t scratch = 0;

    if (off == cursor_off) {
      *sent = seg->records;
      hit = 1;
    }
    if (off >= seg->bytes)
      break;
    rc = spool_read_record(sp, seg, &src, off, &r, seg->legacy ? &scratch : NULL);
    if (rc <= 0) {
      seg->bytes = rc == 0 ? off : seg->bytes;
      break;
    }
    if (r.bad && !seg->legacy) {
      seg->bytes = off;
      sp->bad++;
      SPOOL_LOG_ONCE(sp, SPOOL_LOG_BAD, "spool: %s: bad frame at %lld, rest ignored\n", seg->name,
                     (long long)off);
      break;
    }
    if (!r.bad && r.is_schema)
      seg->last_schema = r.start;
    seg->records += !r.bad;
  }
  spool_src_close(sp, &src);
  return rc < 0 ? rc : hit;
}

static const char spool_cursor_reset_msg[] =
    "spool: cursor missing or corrupt, resending from the oldest file\n";

/* Index every file; files before the cursor's file are taken as sent. */
static void spool_load(struct stats_spool *sp)
{
  char name[SPOOL_NAME_MAX] = "";
  off_t cursor_off = 0;
  size_t i, at = 0;
  int crc = spool_read_cursor(sp, name, &cursor_off);

  if (spool_list(sp) < 0)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_DIR, "spool: cannot list %s\n", sp->dir);
  while (crc == 1 && at < sp->nsegs && strcmp(sp->segs[at].name, name) != 0)
    at++;
  /* Legacy files sort first, so ones before a segment's cursor came from an older daemon later
   * and are unsent: then the cursor cannot be trusted. */
  if (crc == 1 && at < sp->nsegs && sp->segs[0].legacy == sp->segs[at].legacy) {
    while (at-- > 0)
      spool_retire_head(sp, 0);
  } else {
    if (crc != 0 || sp->nsegs > 0)
      SPOOL_LOG_ONCE(sp, SPOOL_LOG_CURSOR, "%s", spool_cursor_reset_msg);
    cursor_off = 0;
  }
  sp->cursor_dirty = crc != 0;
  for (i = 0; i < sp->nsegs;) {
    long sent = 0;
    int rc = spool_scan(sp, &sp->segs[i], i == 0 ? cursor_off : -1, &sent);

    if (rc < 0) {
      SPOOL_LOG_ONCE(sp, SPOOL_LOG_READ, "spool: cannot read %s, skipped\n", sp->segs[i].name);
      spool_remove_seg(sp, i);
      cursor_off = i == 0 ? 0 : cursor_off;
      continue;
    }
    if (i == 0 && rc == 1) {
      sp->cur_off = cursor_off;
      sp->cur_sent = sent;
    } else if (i == 0) {
      SPOOL_LOG_ONCE(sp, SPOOL_LOG_CURSOR, "%s", spool_cursor_reset_msg);
    }
    i++;
  }
  spool_enforce_bounds(sp);
  spool_settle(sp);
  spool_read_from_cursor(sp);
  /* A stale cursor must not survive into a reused segment name; save_cursor logs failures. */
  if (sp->cursor_dirty)
    (void)stats_spool_save_cursor(sp);
}

struct stats_spool *stats_spool_open(const struct stats_spool_config *cfg)
{
  struct stats_spool *sp;
  const struct stats_spool_ops *ops;

  if (cfg == NULL || cfg->dir == NULL || (sp = calloc(1, sizeof(*sp))) == NULL)
    return NULL;
  if ((sp->dir = strdup(cfg->dir)) == NULL) {
    free(sp);
    return NULL;
  }
  ops = cfg->ops;
  sp->ops.writev_fn = ops != NULL && ops->writev_fn != NULL ? ops->writev_fn : writev;
  sp->ops.sync_file_range_fn =
      ops != NULL && ops->sync_file_range_fn != NULL ? ops->sync_file_range_fn : sync_file_range;
  sp->ops.fadvise_fn = ops != NULL && ops->fadvise_fn != NULL ? ops->fadvise_fn : posix_fadvise;
  sp->ops.fdatasync_fn = ops != NULL && ops->fdatasync_fn != NULL ? ops->fdatasync_fn : fdatasync;
  sp->ops.clock_fn = ops != NULL && ops->clock_fn != NULL ? ops->clock_fn : clock_gettime;
  sp->cap = cfg->record_cap;
  sp->guard = cfg->byte_guard != 0 ? cfg->byte_guard : STATS_SPOOL_BYTE_GUARD;
  sp->wfd = -1;
  sp->rd.fd = -1;
  sp->next_seq = 1;
  if (spool_open_dir(sp) == 0)
    spool_load(sp);
  return sp;
}

static int spool_writev_all(struct stats_spool *sp, int fd, struct iovec *iov, int cnt)
{
  while (cnt > 0) {
    ssize_t n = sp->ops.writev_fn(fd, iov, cnt);

    if (n < 0 && errno == EINTR)
      continue;
    if (n <= 0)
      return n < 0 ? spool_err() : -EIO;
    for (; cnt > 0 && (size_t)n >= iov->iov_len; iov++, cnt--)
      n -= (ssize_t)iov->iov_len;
    if (cnt > 0) {
      iov->iov_base = (char *)iov->iov_base + n;
      iov->iov_len -= (size_t)n;
    }
  }
  return 0;
}

static int spool_open_writer(struct stats_spool *sp)
{
  char name[SPOOL_NAME_MAX];
  int fd;

  snprintf(name, sizeof(name), "spool-%016llu.sfs", sp->next_seq++);
  fd = openat(sp->dirfd, name, O_WRONLY | O_CREAT | O_EXCL | O_APPEND | O_CLOEXEC, 0600);
  if (fd < 0)
    return spool_err();
  if (spool_push_seg(sp, name, 0) == NULL) {
    close(fd);
    unlinkat(sp->dirfd, name, 0);
    return -ENOMEM;
  }
  sp->wfd = fd;
  return 0;
}

/* Cut a failed append back to the last whole frame and give up the segment. */
static void spool_abort_write(struct stats_spool *sp, off_t off)
{
  const struct spool_seg *seg = &sp->segs[sp->nsegs - 1];

  if (ftruncate(sp->wfd, off) != 0)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_WRITE, "spool: cannot truncate %s: %s\n", seg->name,
                   strerror(errno));
  spool_close_writer(sp);
  if (seg->records > 0)
    return;
  if (unlinkat(sp->dirfd, seg->name, 0) != 0 && errno != ENOENT)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_UNLINK, "spool: cannot unlink %s: %s\n", seg->name,
                   strerror(errno));
  spool_remove_seg(sp, sp->nsegs - 1);
}

/* Start writeback of the frame now; stats_spool_tick() drops it from the cache later. */
static void spool_writeback(struct stats_spool *sp, off_t off, off_t len)
{
  if (sp->ops.sync_file_range_fn(sp->wfd, off, len, SYNC_FILE_RANGE_WRITE) != 0)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_SYNC, "spool: sync_file_range failed: %s\n", strerror(errno));
  if (sp->wb_cur_len == 0)
    sp->wb_cur_off = off;
  sp->wb_cur_len += len;
}

size_t stats_spool_record_bytes(size_t len)
{
  size_t digits = 1;

  for (size_t v = len; v >= 10; v /= 10)
    digits++;
  return sizeof(SPOOL_FRAME_TAG) - 1 + digits + 1 + len;
}

static int spool_write_record(struct stats_spool *sp, const char *data, size_t len)
{
  char hdr[32];
  struct iovec iov[2];
  struct spool_seg *seg;
  int rc, err = EIO, hlen;
  off_t off;

  if (sp->dirfd < 0 && (rc = spool_open_dir(sp)) < 0)
    return rc;
  seg = sp->wfd >= 0 ? &sp->segs[sp->nsegs - 1] : NULL;
  if (seg != NULL &&
      (seg->records >= STATS_SPOOL_SEG_RECORDS || seg->bytes >= STATS_SPOOL_SEG_BYTES))
    spool_close_writer(sp);
  if (sp->wfd < 0 && (rc = spool_open_writer(sp)) < 0)
    return rc;
  seg = &sp->segs[sp->nsegs - 1];
  hlen = snprintf(hdr, sizeof(hdr), SPOOL_FRAME_TAG "%zu\n", len);
  iov[0] = (struct iovec){.iov_base = hdr, .iov_len = (size_t)hlen};
  iov[1] = (struct iovec){.iov_base = (void *)data, .iov_len = len};
  off = seg->bytes;
  rc = STATS_FAULT("spool_write", seg->name, &err) ? -err : spool_writev_all(sp, sp->wfd, iov, 2);
  if (rc < 0) {
    spool_abort_write(sp, off);
    return rc;
  }
  seg->records++;
  seg->bytes += (off_t)hlen + (off_t)len;
  if (spool_text_is_schema(data, len))
    seg->last_schema = off;
  spool_writeback(sp, off, (off_t)hlen + (off_t)len);
  return 0;
}

int stats_spool_append(struct stats_spool *sp, const char *data, size_t len)
{
  time_t now;
  int rc;

  if (sp == NULL || data == NULL || len == 0)
    return -EINVAL;
  if (len > STATS_SPOOL_RECORD_MAX)
    return -EFBIG;
  now = spool_now(sp);
  if (sp->fallback && now >= 0 && now - sp->fail_sec < STATS_SPOOL_RETRY_SEC)
    return -sp->fail_err;
  rc = spool_write_record(sp, data, len);
  if (rc < 0) {
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_WRITE,
                   "spool: cannot write under %s (%s); samples stay in RAM, retry in %d s\n",
                   sp->dir, strerror(-rc), STATS_SPOOL_RETRY_SEC);
    sp->fallback = 1;
    sp->fail_err = -rc;
    sp->fail_sec = now;
    return rc;
  }
  if (sp->fallback) {
    sp->fallback = 0;
    monitor_release_log_clear_latch(&sp->logged[SPOOL_LOG_WRITE]);
    monitor_log_info("spool: writes under %s resumed\n", sp->dir);
  }
  spool_enforce_bounds(sp);
  return 0;
}

void stats_spool_tick(struct stats_spool *sp)
{
  if (sp == NULL || sp->wfd < 0)
    return;
  if (sp->wb_prev_len > 0)
    spool_fadvise(sp, sp->wfd, sp->wb_prev_off, sp->wb_prev_len);
  sp->wb_prev_off = sp->wb_cur_off;
  sp->wb_prev_len = sp->wb_cur_len;
  sp->wb_cur_len = 0;
}

/* Advance the cursor to end (sent: records of segs[0] before it), count the bad malformed records
 * it passed and drop the range from the page cache; a read position behind it follows. */
static void spool_consume(struct stats_spool *sp, off_t end, long sent, unsigned long bad)
{
  if (sp->rd.fd >= 0 && sp->rd_idx == 0 && end > sp->cur_off)
    spool_fadvise(sp, sp->rd.fd, sp->cur_off, end - sp->cur_off);
  if (bad > 0)
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_BAD, "spool: skipped %lu malformed record(s) in %s\n", bad,
                   sp->segs[0].name);
  sp->cur_off = end;
  sp->cur_sent = sent;
  sp->bad += bad;
  sp->cursor_dirty = 1;
  if (sp->rd_idx == 0 && sp->rd_off < end) {
    sp->rd_off = end;
    sp->rd_sent = sent;
    sp->rd_bad = 0;
  }
}

/* A file vanished under the reader: its unread records are dropped. */
static void spool_lose_read_file(struct stats_spool *sp)
{
  if (sp->rd_idx == 0) {
    spool_retire_head(sp, 1);
    return;
  }
  sp->dropped += (unsigned long)sp->segs[sp->rd_idx].records;
  if (sp->rd_idx + 1 == sp->nsegs)
    spool_close_writer(sp);
  spool_remove_seg(sp, sp->rd_idx);
}

/* Fill b from the read position. Returns the record count, 0 after passing only bad records or
 * a vanished file (the caller retries), or -errno. */
static int spool_fill_batch(struct stats_spool *sp, int max_records, size_t max_bytes,
                            struct stats_spool_batch *b)
{
  const struct spool_seg *seg = &sp->segs[sp->rd_idx];
  off_t off = sp->rd_off;
  unsigned long bad = 0;
  struct spool_rec r;
  size_t len = 0;
  int count = 0, schema = 0, rc;

  if (sp->rd.fd < 0 && (rc = spool_src_open(sp, seg, &sp->rd)) < 0) {
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_READ, "spool: cannot open %s: %s\n", seg->name, strerror(-rc));
    if (rc != -ENOENT)
      return rc;
    spool_lose_read_file(sp);
    return 0;
  }
  while (count < max_records && off < seg->bytes) {
    size_t before = len;

    rc = spool_read_record(sp, seg, &sp->rd, off, &r, &len);
    if (rc < 0) {
      SPOOL_LOG_ONCE(sp, SPOOL_LOG_READ, "spool: cannot read %s: %s\n", seg->name, strerror(-rc));
      return rc;
    }
    if (rc == 0 || r.bad) {
      bad += rc != 0;
      len = before;
      off = rc == 0 ? seg->bytes : r.end;
      continue;
    }
    if (count > 0 && (r.is_schema || len > max_bytes)) {
      len = before;
      break;
    }
    count++;
    off = r.end;
    schema = r.is_schema;
    if (schema)
      break;
  }
  if (count == 0) {
    /* With no batch awaiting an ack ahead of them they are consumed now, else the next batch
     * carries them. */
    if (sp->rd_idx == 0 && sp->rd_off == sp->cur_off) {
      spool_consume(sp, off, sp->cur_sent, bad);
    } else {
      sp->rd_off = off;
      sp->rd_bad += bad;
    }
    return 0;
  }
  sp->buf[len] = '\0';
  *b = (struct stats_spool_batch){.data = sp->buf,
                                  .len = len,
                                  .cap = sp->buf_cap,
                                  .count = count,
                                  .is_schema = schema,
                                  .id = seg->id,
                                  .start = sp->rd_off,
                                  .end = off,
                                  .sent = sp->rd_sent + count,
                                  .bad = sp->rd_bad + bad};
  return count;
}

int stats_spool_next_batch(struct stats_spool *sp, int max_records, size_t max_bytes,
                           struct stats_spool_batch *b)
{
  int rc;

  if (sp == NULL || b == NULL || max_records < 1)
    return -EINVAL;
  *b = (struct stats_spool_batch){0};
  if (sp->pending != NULL && !sp->pending_sent) {
    *b = (struct stats_spool_batch){.data = sp->pending,
                                    .len = sp->pending_len,
                                    .cap = sp->pending_len + 1 + SPOOL_HEADROOM_MARK_MAX,
                                    .count = 1,
                                    .is_schema = 1,
                                    .pending = 1,
                                    .id = sp->pending_id};
    return 1;
  }
  do {
    spool_settle(sp);
    if (sp->nsegs == 0) {
      spool_release_buffers(sp);
      return 0;
    }
    while (sp->rd_idx + 1 < sp->nsegs && sp->rd_off >= sp->segs[sp->rd_idx].bytes) {
      spool_src_close(sp, &sp->rd);
      sp->rd_idx++;
      sp->rd_off = 0;
      sp->rd_sent = 0;
    }
    if (sp->rd_off >= sp->segs[sp->rd_idx].bytes)
      return 0;
    rc = spool_fill_batch(sp, max_records, max_bytes, b);
  } while (rc == 0);
  return rc;
}

void stats_spool_mark_sent(struct stats_spool *sp, const struct stats_spool_batch *b)
{
  if (sp == NULL || b == NULL)
    return;
  if (b->pending) {
    sp->pending_sent = b->id == sp->pending_id;
  } else if (sp->nsegs > 0 && sp->segs[sp->rd_idx].id == b->id && sp->rd_off <= b->start) {
    sp->rd_off = b->end;
    sp->rd_sent = b->sent;
    sp->rd_bad = 0;
  }
}

int stats_spool_commit(struct stats_spool *sp, const struct stats_spool_batch *b)
{
  size_t i = 0;

  if (sp == NULL || b == NULL)
    return -EINVAL;
  if (b->pending) {
    if (sp->pending == NULL || sp->pending_id != b->id)
      return -ESTALE;
    free(sp->pending);
    sp->pending = NULL;
    sp->pending_len = 0;
    sp->pending_sent = 0;
    return 0;
  }
  while (i < sp->nsegs && sp->segs[i].id != b->id)
    i++;
  if (i == sp->nsegs || (i == 0 && b->end <= sp->cur_off))
    return -ESTALE;
  /* Earlier files were read to their end and their batches committed first. */
  while (i-- > 0)
    spool_retire_head(sp, 0);
  spool_consume(sp, b->end, b->sent, b->bad);
  spool_settle(sp);
  if (sp->nsegs == 0)
    spool_release_buffers(sp);
  return 0;
}

void stats_spool_rewind(struct stats_spool *sp)
{
  if (sp == NULL)
    return;
  spool_read_from_cursor(sp);
  sp->pending_sent = 0;
}

static int spool_write_cursor(struct stats_spool *sp)
{
  char text[SPOOL_NAME_MAX + 48];
  struct iovec iov = {.iov_base = text};
  int fd, rc;

  iov.iov_len = (size_t)snprintf(text, sizeof(text), "file=%s offset=%lld\n", sp->segs[0].name,
                                 (long long)sp->cur_off);
  fd = openat(sp->dirfd, SPOOL_CURSOR_TMP, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
  if (fd < 0)
    return spool_err();
  rc = spool_writev_all(sp, fd, &iov, 1);
  if (close(fd) != 0 && rc == 0)
    rc = spool_err();
  if (rc == 0 && renameat(sp->dirfd, SPOOL_CURSOR_TMP, sp->dirfd, SPOOL_CURSOR) != 0)
    rc = spool_err();
  return rc;
}

int stats_spool_save_cursor(struct stats_spool *sp)
{
  int rc;

  if (sp == NULL)
    return -EINVAL;
  if (!sp->cursor_dirty)
    return 0;
  if (sp->dirfd < 0)
    return -EBADF;
  if (sp->nsegs > 0)
    rc = spool_write_cursor(sp);
  else
    rc = unlinkat(sp->dirfd, SPOOL_CURSOR, 0) == 0 || errno == ENOENT ? 0 : spool_err();
  if (rc < 0) {
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_CURSOR, "spool: cannot save the cursor under %s: %s\n", sp->dir,
                   strerror(-rc));
    return rc;
  }
  sp->cursor_dirty = 0;
  return 0;
}

void stats_spool_get_counters(const struct stats_spool *sp, struct stats_spool_counters *c)
{
  if (c == NULL)
    return;
  *c = (struct stats_spool_counters){0};
  if (sp == NULL)
    return;
  c->spooled = spool_unsent(sp);
  c->bytes = spool_total_bytes(sp);
  c->dropped = sp->dropped;
  c->fallback = sp->fallback;
  c->bad = sp->bad;
}

int stats_spool_empty(const struct stats_spool *sp)
{
  return sp == NULL || (sp->nsegs == 0 && sp->pending == NULL && sp->wfd < 0);
}

int stats_spool_close(struct stats_spool *sp)
{
  int rc = 0, crc;

  if (sp == NULL)
    return 0;
  if (sp->wfd >= 0 && sp->ops.fdatasync_fn(sp->wfd) != 0) {
    rc = spool_err();
    SPOOL_LOG_ONCE(sp, SPOOL_LOG_WRITE, "spool: fdatasync failed: %s\n", strerror(-rc));
  }
  spool_close_writer(sp);
  crc = sp->dirfd >= 0 ? stats_spool_save_cursor(sp) : 0;
  rc = rc != 0 ? rc : crc;
  spool_src_close(sp, &sp->rd);
  if (sp->dirfd >= 0 && close(sp->dirfd) != 0 && rc == 0)
    rc = spool_err();
  spool_release_buffers(sp);
  free(sp->pending);
  free(sp->segs);
  free(sp->dir);
  free(sp);
  return rc;
}

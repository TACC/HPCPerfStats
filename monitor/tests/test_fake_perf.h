/* Test helpers for the direct-perf readers: a throwaway sysfs tree under TMPDIR and a fake
 * perf_event_open whose fds are pipes, so tests feed {value, enabled, running} samples. */
#ifndef TEST_FAKE_PERF_H_
#define TEST_FAKE_PERF_H_

#include <stdint.h>
#include <linux/perf_event.h>

#define FAKE_PERF_MAX 128

struct fake_perf_call {
  uint32_t type;
  uint64_t config;
  uint64_t read_format;
  int pinned;
  int exclusive;
  int cpu;
  int rfd;      /* returned to the code under test (it closes it) */
  int wfd;      /* kept by the test */
  int group_fd; /* fake_perf_open_group's group_fd (-1: leader or ungrouped) */
  int disabled; /* attr.disabled at open */
  int enabled;  /* counting now: !disabled at open, then fake_perf_ioctl ENABLE / DISABLE */
};

extern struct fake_perf_call g_fake_perf_calls[FAKE_PERF_MAX];
extern int g_fake_perf_n;

#define FAKE_IOCTL_MAX 512

/* One fake_perf_ioctl call, in call order. */
struct fake_ioctl_call {
  int fd;
  unsigned long request;
  unsigned long arg;
  int rc;
};

extern struct fake_ioctl_call g_fake_ioctl_calls[FAKE_IOCTL_MAX];
extern int g_fake_ioctl_n;

/** Creates a fresh tree root under TMPDIR into @p root (cap bytes). */
void fake_sysfs_init(char *root, unsigned long cap);
/** Writes @p content to <root>/<rel>, creating parent directories. */
void fake_sysfs_write(const char *root, const char *rel, const char *content);
/** Creates directory <root>/<rel> (and parents). */
void fake_sysfs_mkdir(const char *root, const char *rel);
/** Removes the whole tree. */
void fake_sysfs_rm(const char *root);

/** perf_open_fn: records the call and returns a pipe read end, or fails (errno ENOENT) when
 * the attr config matches fake_perf_fail(). */
int fake_perf_open(const struct perf_event_attr *attr, int cpu);
/** Fail opens with @p config on @p cpu (-1 = every CPU). */
void fake_perf_fail(uint64_t config, int cpu);
/** fake_perf_fail with a chosen errno (default ENOENT). */
void fake_perf_fail_errno(uint64_t config, int cpu, int err);
/** Writes one {value, enabled, running} sample for the fd returned by call @p idx. */
void fake_perf_push(int idx, uint64_t value, uint64_t enabled, uint64_t running);
/** Index of the open call with @p config on @p cpu (and @p type when non-zero), or -1. */
int fake_perf_find(uint32_t type, uint64_t config, int cpu);
/** 1 when the code under test closed the fd of call @p idx (checked on the pipe itself, so a
 * reused fd number, e.g. syslog's socket, cannot fool it). */
int fake_perf_closed(int idx);
/** Closes the write ends and forgets every call, ioctl and failure rule. */
void fake_perf_reset(void);

/** perf_group_open_fn: fake_perf_open that also records @p group_fd and attr.disabled. */
int fake_perf_open_group(const struct perf_event_attr *attr, int cpu, int group_fd);
/** Writes one PERF_FORMAT_GROUP sample {nr, enabled, running, values[nr]} for the leader fd of
 * call @p idx. */
void fake_perf_push_group(int idx, uint64_t nr, uint64_t enabled, uint64_t running,
                          const uint64_t *values);
/** perf_ioctl_fn: logs the call; PERF_EVENT_IOC_ENABLE / DISABLE set the fd's enabled state
 * (and its group members' with PERF_IOC_FLAG_GROUP), or fail per fake_perf_ioctl_fail. */
int fake_perf_ioctl(int fd, unsigned long request, unsigned long arg);
/** Fail @p request on @p fd (-1: every fd) with @p err; @p err 0 removes the rule. */
void fake_perf_ioctl_fail(int fd, unsigned long request, int err);
/** Index of the newest open call that returned @p fd, or -1. */
int fake_perf_index_of_fd(int fd);
/** Groups enabled on @p cpu now: open group leaders (PERF_FORMAT_GROUP) whose state is on. */
int fake_perf_groups_enabled(int cpu);

/** perf_clock_fn: the fake monotonic clock in ns (fake_clock_set). */
uint64_t fake_clock_ns(void);
void fake_clock_set(uint64_t ns);

#endif

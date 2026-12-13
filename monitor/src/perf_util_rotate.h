/* Self-rotation of core / uncore perf event sets that do not fit the PMU counters.
 *
 * An event is either always on (its own fd, enabled from open, read every collect) or a member
 * of one of G perf groups that each fit the counters left after the always-on events. Exactly
 * one group is enabled at a time, on one global group index shared by every CPU: each collect
 * reads the always-on fds and the active group (one PERF_FORMAT_GROUP read per CPU), and the
 * rotation step after the CPU loop disables the active group and enables the next one
 * (PERF_EVENT_IOC_{DISABLE,ENABLE} with PERF_IOC_FLAG_GROUP). The active group's delta is scaled
 * by enabled / running and by the wall time since that group's previous active read, so the
 * bridged deltas cover the collects it did not count; the other groups publish ROTATED_OUT.
 * Opens happen at begin / SIGHUP (and on a holder budget re-plan, perf_rotate_reopen), never in
 * collect. Portable C: builds and unit-tests on every host (tests/test_perf_util_rotate.c). */
#ifndef PERF_UTIL_ROTATE_H
#define PERF_UTIL_ROTATE_H

#include <stddef.h>
#include <stdint.h>
#include <linux/perf_event.h>

#include "perf_util.h"
#include "stats_sentinel.h"

/** Opens one counting event on @p cpu (pid -1) in the group led by @p group_fd (-1: a new
 * group or an ungrouped event); returns an fd or -1 with errno set. Injectable for tests. */
typedef int (*perf_group_open_fn)(const struct perf_event_attr *attr, int cpu, int group_fd);
/** ioctl(@p fd, @p request, @p arg); 0 or -1 with errno set. Injectable for tests. */
typedef int (*perf_ioctl_fn)(int fd, unsigned long request, unsigned long arg);
/** Monotonic clock in ns. Injectable for tests. */
typedef uint64_t (*perf_clock_fn)(void);

/** perf_event_open(attr, -1, cpu, group_fd, CLOEXEC); an fd or -1 with errno set. */
int perf_group_open_cpu(const struct perf_event_attr *attr, int cpu, int group_fd);
/** ioctl(fd, request, arg): the rotator passes PERF_IOC_FLAG_GROUP as @p arg. */
int perf_ioctl_cpu(int fd, unsigned long request, unsigned long arg);

/** Injection points; a NULL member uses the real call (perf_group_open_cpu, perf_ioctl_cpu,
 * CLOCK_MONOTONIC). */
struct perf_rotate_hooks {
  perf_group_open_fn open;
  perf_ioctl_fn ioctl;
  perf_clock_fn now_ns;
};

/** Most events one perf group holds (leader included). */
#define PERF_ROTATE_MAX_MEMBERS 32
/** group_of value of an always-on event. */
#define PERF_ROTATE_ALWAYS_ON (-1)

/** One event of a set to partition: its general counter slots (0 for a fixed counter, 2 for a
 * paired AMD event), its composite id (> 0: events one published key sums, placed in one group
 * when they fit together; 0: none), and whether it stays always on. */
struct perf_rotate_event {
  unsigned int slots;
  int composite;
  int always_on;
};

/**
 * Splits the rotated events into groups that each fit the counters left after the always-on
 * events (capacity = @p free_counters - sum of always-on slots): first-fit decreasing by slots,
 * ties by lowest event index; a composite is placed as one bundle when its members fit
 * together, else member by member; at most PERF_ROTATE_MAX_MEMBERS events per group.
 * @p group_out[i] gets the event's group (0..G-1) or PERF_ROTATE_ALWAYS_ON.
 * @return G (1 when nothing rotates or every rotated event fits one group), or -1 when an event
 * is rotated and the capacity is below 1, when one event does not fit the capacity, or on
 * invalid arguments.
 */
int perf_rotate_partition(const struct perf_rotate_event *ev, size_t n, unsigned int free_counters,
                          int *group_out);

/** One rotator: the fds of one event set on a list of CPUs (opaque). */
struct perf_rotate;

/**
 * Opens @p n_events events on each of @p n_cpus CPUs: always-on events (@p group_of[e] ==
 * PERF_ROTATE_ALWAYS_ON) ungrouped and enabled; group members disabled with PERF_FORMAT_GROUP,
 * the first member that opens leading its group on that CPU. Every fd's previous sample is
 * seeded with the zero counts of a fresh event, so the first read measures from open. Group 0
 * is then enabled on every CPU. An event that fails to open keeps its errno sentinel
 * (perf_open_sentinel) on every read. @p attrs and @p cpus are copied.
 * @return the rotator, or NULL on invalid arguments (a group out of range or over
 * PERF_ROTATE_MAX_MEMBERS, @p n_groups < 1) or out of memory.
 */
struct perf_rotate *perf_rotate_open(const struct perf_event_attr *attrs, const int *group_of,
                                     size_t n_events, int n_groups, const int *cpus, int n_cpus,
                                     const struct perf_rotate_hooks *hooks);

/** Re-plan (holder budget change): closes every fd, opens the same events with the new
 * partition, seeds, enables group 0 and restarts at index 0. @return 0, or -1 on invalid
 * arguments or out of memory, checked before anything closes: the current plan stays open. */
int perf_rotate_reopen(struct perf_rotate *r, const int *group_of, int n_groups);

/** Closes every fd and frees @p r (NULL is a no-op); clears perf_rotate_core when it is @p r. */
void perf_rotate_close(struct perf_rotate *r);

/** Group count G (1 for NULL: nothing rotates). */
int perf_rotate_groups(const struct perf_rotate *r);

/** The global active group index (0 for NULL). */
int perf_rotate_active(const struct perf_rotate *r);

/** One event's reading for one collect on one CPU. */
struct perf_rotate_sample {
  double delta;               /* scaled (and wall-scaled) count; 0 unless status is OK */
  enum stats_sentinel status; /* OK, or why the event has no value this collect */
  struct perf_times times;    /* {enabled, running} deltas this collect, 0 when not read */
};

/**
 * Reads CPU slot @p cpu_slot (an index into the open's @p cpus): every always-on fd, and the
 * active group with one read; members of the other groups get ROTATED_OUT. A group's first read
 * after an ENABLE that failed gives READ_FAILED without a read. @p out holds n_events entries;
 * a @p cpu_slot out of range gives READ_FAILED on every event.
 */
void perf_rotate_read_cpu(struct perf_rotate *r, int cpu_slot, struct perf_rotate_sample *out);

/** Rotation step, once per collect after every CPU is read: on each CPU disable the enabled
 * group and enable the next one; the global index always advances. No-op for NULL or G <= 1. */
void perf_rotate_step(struct perf_rotate *r);

/** Registers @p r as the core reader's rotator, which cpu_counter_metrics steps after each
 * CPU loop and whose G the `$cpu_counter_mode` banner prints. */
void perf_rotate_set_core(struct perf_rotate *r);

/** The registered core rotator, or NULL. */
struct perf_rotate *perf_rotate_core(void);

#endif

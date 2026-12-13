#ifndef CPU_COUNTER_METRICS_X86_PUBLISH_H_
#define CPU_COUNTER_METRICS_X86_PUBLISH_H_

#include "x86_core_perf.h"

struct schema;
struct stats;

/* Measured x86_core_perf lifetimes for one CPU. Shared W=48 keys carry the lifetime modulo 2^48
 * (O11); fp_ops_retired (FLOP-weighted sum over the mode's FLOP-total members), amd_fp_dp_ops
 * (Zen5 packed + scalar double) and the D6 pmu_* times are W=64. An event that did not measure
 * this interval publishes its code (ROTATED_OUT while its group is not counting), in every mode.
 * A composite key (fp_ops_retired, amd_fp_dp_ops) merges its members' codes with
 * stats_sentinel_merge, never a partial sum; when its members sit in different rotation groups, a
 * member rotated out after it measured counts as measured, so the key publishes the sum of the
 * members' last measured lifetimes (monotone) once every member measured since begin. A key whose
 * event is not present on this CPU (no class row, or an ENOENT-class open failure) is left unset:
 * the caller's stats_set_missing_all(NOT_PRESENT) marks it, together with every key x86 never
 * publishes (cpu_util_*, cpu_clock_est_cycles, arm_*, dram_chan*). With @p is_amd set, the Intel
 * fixed-counter names (instr_retired_any, cycles_unhalted_core, cycles_unhalted_ref, mperf) are
 * left unset too: AMD publishes instructions and cycles only as instr_retired and aperf. */
void publish_x86_measured_stats(struct stats *stats, const struct x86_core_counts *c, int is_amd);

/* Sets schema option G=<plan->groups> on every host_cpu_hw key that can publish ROTATED_OUT
 * under @p plan (a key whose event is in a rotation group, a composite with a member in one) and
 * clears it on the others; called after each begin (x86_core_perf_plan). Keys missing from
 * @p sc are skipped. */
void publish_x86_rotation_groups(struct schema *sc, const struct x86_core_plan *plan, int is_amd);

#endif

#ifndef CPU_COUNTER_METRICS_ARM_PUBLISH_H_
#define CPU_COUNTER_METRICS_ARM_PUBLISH_H_

#include "arm_core_perf.h"

struct schema;
struct stats;

/* One logical CPU over one collect interval: util percent from /proc/stat, clock from cpufreq. */
struct arm_cpu_sample {
  double util_total;
  double util_user;
  double util_nice;
  double util_sys;
  double util_irq;
  double clock_khz;
};

void arm_accumulate_from_util_sample(int i, const struct arm_cpu_sample *sample,
                                     long long delta_us);
/* Util accumulators, fail-soft cycles (aperf / mperf / cpu_clock_est_cycles) and the
 * arm_dram_bw_bytes estimate. Never instr_retired / FP / arm_est_flops (O15). */
void publish_arm_cpu_stats(struct stats *stats, int i);
/* Measured arm_core_perf lifetimes: CYC > 0 overwrites the three cycle keys (O16); D1 keys
 * (W=64), instr_retired / arm_int8_ops / arm_int16_ops modulo 2^48 (O11); arm_est_flops =
 * FP_FIXED_OPS_SPEC + FP_SCALE_OPS_SPEC (members split across rotation groups: the sum of their
 * last measured lifetimes once both measured). A key whose event did not measure this collect
 * gets the event's sentinel (ROTATED_OUT while its group is rotated out). D6: pmu_enabled_time /
 * pmu_running_time (ns, W=64) when any event is open, plus pmu_solo_running_time when the core's
 * counter count is known. */
void publish_arm_measured_stats(struct stats *stats, const struct arm_core_counts *m);
/* Schema option G=<plan G> on every host_cpu_hw key whose event rotates in @p plan, cleared on
 * the others (schema_set_rotation_groups); run after each arm_core_perf_begin. */
void publish_arm_rotation_groups(struct schema *sc, const struct arm_core_plan *plan);

#endif

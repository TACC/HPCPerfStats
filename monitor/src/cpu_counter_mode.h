/* cpu_counter_mode conf key: which Intel / AMD core PMU events host_cpu_hw opens (x86 only).
 * AUTO resolves to FIT or FULL at begin (x86_core_perf_resolve_mode); aarch64 ignores it. */
#ifndef CPU_COUNTER_MODE_H
#define CPU_COUNTER_MODE_H

enum cpu_counter_mode {
  CPU_COUNTER_MODE_AUTO = 0,
  CPU_COUNTER_MODE_FIT,
  CPU_COUNTER_MODE_FULL,
};

/* Conf / banner spelling ("auto", "fit", "full"). */
static inline const char *cpu_counter_mode_name(enum cpu_counter_mode mode)
{
  switch (mode) {
  case CPU_COUNTER_MODE_FIT:
    return "fit";
  case CPU_COUNTER_MODE_FULL:
    return "full";
  default:
    return "auto";
  }
}

#endif

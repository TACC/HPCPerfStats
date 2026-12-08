/* cpu_counter_mode conf key: which core PMU events host_cpu_hw opens, on x86 (Intel / AMD,
 * x86_core_perf) and on Grace (arm_core_perf). AUTO resolves to REDUCED or FULL at begin. */
#ifndef CPU_COUNTER_MODE_H
#define CPU_COUNTER_MODE_H

enum cpu_counter_mode {
  CPU_COUNTER_MODE_AUTO = 0,
  CPU_COUNTER_MODE_REDUCED,
  CPU_COUNTER_MODE_FULL,
};

/* Conf / banner spelling ("auto", "reduced", "full"). */
static inline const char *cpu_counter_mode_name(enum cpu_counter_mode mode)
{
  switch (mode) {
  case CPU_COUNTER_MODE_REDUCED:
    return "reduced";
  case CPU_COUNTER_MODE_FULL:
    return "full";
  default:
    return "auto";
  }
}

/* The AUTO rule shared by both backends: FULL only when the core PMU's mux interval is above the
 * kernel default (one timer tick, at least 1 ms), else REDUCED. Both values in ms; a negative one
 * is unknown and gives REDUCED (the caller logs that). */
static inline enum cpu_counter_mode cpu_counter_mode_auto_resolve(long interval_ms, long default_ms)
{
  return (interval_ms >= 0 && default_ms >= 0 && interval_ms > default_ms)
             ? CPU_COUNTER_MODE_FULL
             : CPU_COUNTER_MODE_REDUCED;
}

#endif

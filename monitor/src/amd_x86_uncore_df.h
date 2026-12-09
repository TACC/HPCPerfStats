#ifndef _AMD_X86_UNCORE_DF_H_
#define _AMD_X86_UNCORE_DF_H_

#include "x86_uncore_perf.h"

/* amd_x86_uncore_df_{rome,milan,genoa,turin}: 64-byte DRAM transfers over the sockets the PMU
 * counts (socket 0 only on el8 kernels; begin logs that). Rome / Milan: one `chan<N>` row per DRAM
 * channel of the amd_df PMU, read + write in one event (dram_data_beats). Genoa / Turin: one
 * `chan<N>` row per amd_umc_<N> memory controller (N = the kernel's UMC index; 24 on Turin, 12 on
 * el8 Genoa), read and write CAS split into dram_read_beats / dram_write_beats; without an
 * amd_umc PMU, the amd_df Zen4 / Zen5 set (12 channel rows). */
#define AMD_X86_UNCORE_DF_KEYS                                                                     \
  X(dram_data_beats, "E,W=48", ""), X(dram_read_beats, "E,W=48", ""),                              \
      X(dram_write_beats, "E,W=48", ""), X86_UNCORE_PMU_TIME_KEYS

/** AMD uncore fit gate, then x86_uncore_perf_begin: @p profile (or @p fallback when it is not NULL
 * and no PMU of @p profile exists) opens when its events per CPU fit the n_counters of the
 * profile, or when cpu_counter_mode is full, or auto with the amd_df perf_event_mux_interval_ms
 * above the kernel default (cpu_counter_mode_auto_resolve; unreadable = default, one WARN).
 * Otherwise every key of the type emits DISABLED and no fd opens. Decided at begin only (a SIGHUP
 * re-begin re-decides); the verdict goes on the begin line.
 * @return what x86_uncore_perf_begin returns. */
int amd_uncore_fit(struct stats_type *type, struct x86_uncore_perf *u, int cpu_matches,
                   const struct x86_uncore_profile *profile,
                   const struct x86_uncore_profile *fallback);

#endif

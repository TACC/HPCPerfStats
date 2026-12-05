/* NVIDIA GPU collect and schema emission: NVML + GPM on GPM-capable GPUs, DCGM otherwise. */
#include <limits.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "dcgm_gpu_api.h"
#include "dcgm_watch_policy.h"
#include "nvidia_gpu.h"
#include "nvidia_gpu_dcgm_field.h"
#include "nvidia_gpu_estimate.h"
#include "nvidia_gpu_nvml.h"
#include "monitor_log.h"
#include "stats.h"
#include "trace.h"
#include "nvidia_gpu_dcgm_compat.h"
#include "nvidia_gpu_dcgm_watch.h"
#include "monitor_release_log.h"

static unsigned long long g_gpu_est_flops[DCGM_MAX_NUM_DEVICES];
static unsigned long long g_gpu_est_mem_read_bytes[DCGM_MAX_NUM_DEVICES];
static unsigned long long g_gpu_est_mem_write_bytes[DCGM_MAX_NUM_DEVICES];
static unsigned long long g_gpu_est_mem_total_bytes[DCGM_MAX_NUM_DEVICES];
static unsigned long long g_gpu_io_link_total_bytes[DCGM_MAX_NUM_DEVICES];
/* Integrated link bytes per GPU, in NVIDIA_GPU_LINK_* order (published as the E counters). */
enum {
  NVIDIA_GPU_LINK_PCIE_TX,
  NVIDIA_GPU_LINK_PCIE_RX,
  NVIDIA_GPU_LINK_NVLINK_TX,
  NVIDIA_GPU_LINK_NVLINK_RX,
  NVIDIA_GPU_LINK_COUNT
};
static unsigned long long g_gpu_link_bytes[DCGM_MAX_NUM_DEVICES][NVIDIA_GPU_LINK_COUNT];
static long long g_gpu_prev_collect_us = 0;
/* 1 while the NVML+GPM source serves every GPU; set by begin, cleared for good by a mid-run
 * NVML failure (the DCGM path takes over on the next collect). */
static int g_gpu_nvml_active;
static int g_gpu_nvml_given_up;

static unsigned long long clamp_double_to_ull(double v)
{
  if (v <= 0.0)
    return 0ULL;
  if (v >= (double)ULLONG_MAX)
    return ULLONG_MAX;
  return (unsigned long long)(v + 0.5);
}

/* Integrate each link rate; the link total only grows on a tick where every rate was read. */
static void nvidia_gpu_io_link_accumulate(unsigned int gid, const dcgm_data_t *row,
                                          long long delta_us, int total_ok)
{
  const uint64_t rates[NVIDIA_GPU_LINK_COUNT] = {row->prof_pcie_tx_bytes, row->prof_pcie_rx_bytes,
                                                 row->prof_nvlink_tx_bytes,
                                                 row->prof_nvlink_rx_bytes};
  int k;

  if (gid >= DCGM_MAX_NUM_DEVICES)
    return;
  for (k = 0; k < NVIDIA_GPU_LINK_COUNT; k++) {
    unsigned long long add =
        nvidia_gpu_rate_integrate((double)rates[k], delta_us, &g_gpu_link_bytes[gid][k]);

    if (total_ok)
      g_gpu_io_link_total_bytes[gid] += add;
  }
}

static int list_field_values(unsigned int gpu_id, dcgmFieldValue_v1 *values, int num_values,
                             void *userdata)
{
  dcgm_data_t *data = (dcgm_data_t *)userdata;

  if (gpu_id >= DCGM_MAX_NUM_DEVICES)
    return -1;
  for (int i = 0; i < num_values; i++)
    nvidia_gpu_dcgm_field_apply(&data[gpu_id], &values[i]);
  return 0;
}

static int nvidia_gpu_collect_dev(struct stats *stats, const dcgm_data_t *row, unsigned int gid,
                                  int gpu_count, long long delta_us)
{
  struct nvidia_gpu_estimate_codes est_codes;
  struct nvidia_gpu_row_miss miss[NVIDIA_GPU_ESTIMATE_MISS_MAX];
  double flops_rate;
  double mem_bw_rate;
  int nmiss;

  nvidia_gpu_estimate_rates(row, &flops_rate, &mem_bw_rate);
  /* An estimate whose inputs were not read is neither accumulated nor published as a value. */
  nvidia_gpu_estimate_row_codes(row, &est_codes);

  nvidia_gpu_io_link_accumulate(gid, row, delta_us, est_codes.link == STATS_SENTINEL_OK);

  /* W=64 lifetime counters: they wrap modulo 2^64, never saturate (a saturated counter's delta
   * reads 0 for good). */
  if (est_codes.flops == STATS_SENTINEL_OK)
    nvidia_gpu_rate_integrate(flops_rate, delta_us, &g_gpu_est_flops[gid]);
  if (est_codes.mem == STATS_SENTINEL_OK) {
    unsigned long long mem =
        nvidia_gpu_rate_integrate(mem_bw_rate, delta_us, &g_gpu_est_mem_total_bytes[gid]);

    g_gpu_est_mem_read_bytes[gid] += mem / 2ULL;
    g_gpu_est_mem_write_bytes[gid] += mem - mem / 2ULL;
  }

  stats_set(stats, "temperature", I64_TO_LLU(row->temperature));
  stats_set(stats, "gpu_util", I64_TO_LLU(row->gpu_util));
  stats_set(stats, "gpu_mem_util", I64_TO_LLU(row->mem_util));
  stats_set(stats, "gpu_mem_total_mb", I64_TO_LLU(row->fb_total_mb));
  stats_set(stats, "gpu_mem_used_mb", I64_TO_LLU(row->fb_used_mb));
  stats_set(stats, "gpu_mem_free_mb", I64_TO_LLU(row->fb_free_mb));
  stats_set(stats, "gpu_sm_clock", I64_TO_LLU(row->sm_clock));
  stats_set(stats, "power_usage", DBL_TO_LLU(row->power_usage));
  stats_set(stats, "fp64_active", DBL_TO_LLU_PERCENT(row->fp64_active));
  stats_set(stats, "fp32_active", DBL_TO_LLU_PERCENT(row->fp32_active));
  stats_set(stats, "fp16_active", DBL_TO_LLU_PERCENT(row->fp16_active));
  stats_set(stats, "sm_active", DBL_TO_LLU_PERCENT(row->sm_active));
  stats_set(stats, "sm_occupancy", DBL_TO_LLU_PERCENT(row->sm_occupancy));
  stats_set(stats, "tensor_active", DBL_TO_LLU_PERCENT(row->tensor_active));
  stats_set(stats, "tensor_imma_active", DBL_TO_LLU_PERCENT(row->tensor_imma_active));
  stats_set(stats, "tensor_hmma_active", DBL_TO_LLU_PERCENT(row->tensor_hmma_active));
  stats_set(stats, "tensor_dfma_active", DBL_TO_LLU_PERCENT(row->tensor_dfma_active));
  stats_set(stats, "tensor_dmma_active", DBL_TO_LLU_PERCENT(row->tensor_dmma_active));
  stats_set(stats, "integer_active", DBL_TO_LLU_PERCENT(row->integer_active));
  stats_set(stats, "gpu_dram_active", DBL_TO_LLU_PERCENT(row->dram_active));
  stats_set(stats, "gpu_pcie_tx_bytes", g_gpu_link_bytes[gid][NVIDIA_GPU_LINK_PCIE_TX]);
  stats_set(stats, "gpu_pcie_rx_bytes", g_gpu_link_bytes[gid][NVIDIA_GPU_LINK_PCIE_RX]);
  stats_set(stats, "gpu_nvlink_tx_bytes", g_gpu_link_bytes[gid][NVIDIA_GPU_LINK_NVLINK_TX]);
  stats_set(stats, "gpu_nvlink_rx_bytes", g_gpu_link_bytes[gid][NVIDIA_GPU_LINK_NVLINK_RX]);
  stats_set(stats, "gpu_pcie_replay_counter", I64_TO_LLU(row->pcie_replay_counter));
  stats_set(stats, "clocks_event_reasons", I64_TO_LLU(row->clocks_event_reasons));
  stats_set(stats, "gpu_flops_rate", clamp_double_to_ull(flops_rate));
  stats_set(stats, "gpu_mem_bw_bytes_rate", clamp_double_to_ull(mem_bw_rate));
  stats_set(stats, "gpu_flops", g_gpu_est_flops[gid]);
  stats_set(stats, "gpu_mem_read_bytes", g_gpu_est_mem_read_bytes[gid]);
  stats_set(stats, "gpu_mem_write_bytes", g_gpu_est_mem_write_bytes[gid]);
  stats_set(stats, "gpu_mem_total_bytes", g_gpu_est_mem_total_bytes[gid]);
  stats_set(stats, "gpu_io_link_total_bytes", g_gpu_io_link_total_bytes[gid]);
  stats_set(stats, "gpu_count", (unsigned long long)(gpu_count < 0 ? 0 : gpu_count));
  nmiss = nvidia_gpu_estimate_miss_list(row, &est_codes, miss);
  for (int k = 0; k < nmiss; k++)
    stats_set_missing(stats, miss[k].key, (enum stats_sentinel)miss[k].code);
  return 0;
}

/* One collect on the NVML path. Returns rows emitted, or -1 when NVML failed (caller falls back). */
static int nvidia_gpu_collect_nvml(struct stats_type *type, long long now_us, long long delta_us)
{
  int ndev = nvidia_gpu_nvml_ndev();
  int i, nr = 0;

  if (ndev > DCGM_MAX_NUM_DEVICES)
    ndev = DCGM_MAX_NUM_DEVICES;
  g_nvidia_gpu_runtime_ndev = ndev; /* shared-node GPU rows (job_shared_emit.c) */
  for (i = 0; i < ndev; i++) {
    dcgm_data_t row;
    struct stats *stats;
    char dev[16];

    memset(&row, 0, sizeof(row));
    if (nvidia_gpu_nvml_fill(i, now_us, &row) != 0)
      return -1;
    nvidia_gpu_nvml_row_shape(i, &row);
    snprintf(dev, sizeof(dev), "%d", i);
    stats = get_current_stats(type, dev);
    if (stats == NULL) {
      g_nvidia_gpu_stats_alloc_skips++;
      continue;
    }
    if (nvidia_gpu_collect_dev(stats, &row, (unsigned int)i, ndev, delta_us) == 0)
      nr++;
  }
  return nr;
}

static int nvidia_gpu_begin(struct stats_type *type)
{
  (void)type;
  if (g_gpu_nvml_active || g_gpu_nvml_given_up)
    return 0;
  /* Device shape (CC, SM count) for gpu_flops on either path; needs no GPM. */
  (void)nvidia_gpu_nvml_probe_shapes();
  if (nvidia_gpu_nvml_prepare() == 0) {
    g_gpu_nvml_active = 1;
    nvidia_gpu_runtime_release(); /* a DCGM engine kept from before the reload has no user now */
    monitor_log_info("nvidia_gpu: source NVML+GPM (%d GPUs)\n", nvidia_gpu_nvml_ndev());
  } else {
    monitor_log_info("nvidia_gpu: source DCGM (NVML+GPM unavailable: %s)\n",
                     nvidia_gpu_nvml_last_error());
  }
  return 0;
}

static void nvidia_gpu_collect(struct stats_type *type)
{
  int i;
  int nr = 0;
  long long delta_us = 0;
  long long now_us = 0;
  dcgmReturn_t rc = DCGM_ST_OK;
  dcgm_data_t *dcgm_data = NULL;
  int fail_stage = NVIDIA_GPU_FAIL_NONE;
  {
    struct timespec mono;
    if (clock_gettime(CLOCK_MONOTONIC, &mono) == 0) {
      now_us = (long long)mono.tv_sec * 1000000LL + (long long)mono.tv_nsec / 1000LL;
      if (g_gpu_prev_collect_us > 0 && now_us > g_gpu_prev_collect_us)
        delta_us = now_us - g_gpu_prev_collect_us;
      g_gpu_prev_collect_us = now_us;
    }
  }

  if (g_gpu_nvml_active) {
    nr = nvidia_gpu_collect_nvml(type, now_us, delta_us);
    if (nr >= 0)
      goto out;
    monitor_log_warn("nvidia_gpu: NVML+GPM failed (%s); switching to DCGM\n",
                     nvidia_gpu_nvml_last_error());
    nvidia_gpu_nvml_cleanup();
    g_gpu_nvml_active = 0;
    g_gpu_nvml_given_up = 1;
    g_nvidia_gpu_runtime_ndev = 0;
    nr = 0;
    fail_stage = NVIDIA_GPU_FAIL_FETCH;
    goto out;
  }

  if (nvidia_gpu_runtime_prepare(&fail_stage) < 0)
    goto out;

  /*
   * dcgmGetLatestValues passes each GPU's DCGM id (not 0..ndev-1) to list_field_values.
   * Size the scratch array by DCGM_MAX_NUM_DEVICES so callbacks never write past the end.
   */
  dcgm_data = (dcgm_data_t *)calloc((size_t)DCGM_MAX_NUM_DEVICES, sizeof(*dcgm_data));
  if (dcgm_data == NULL) {
    fail_stage = NVIDIA_GPU_FAIL_ALLOC;
    ERROR("Failed to allocate DCGM data buffer\n");
    goto out;
  }

  rc = STATS_FAULT("dcgm_fetch", NULL, &errno)
           ? DCGM_ST_GENERIC_ERROR
           : dcgmGetLatestValues(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_group,
                                 g_nvidia_gpu_runtime_field_group, &list_field_values, dcgm_data);
  if (rc != DCGM_ST_OK) {
    fail_stage = NVIDIA_GPU_FAIL_FETCH;
    ERROR("DCGM fetch latest values failed: %s\n", nvidia_gpu_dcgm_err(rc));
    /* Keep the engine; the next prepare rebuilds the groups after the retry backoff. */
    nvidia_gpu_runtime_reset_groups();
    dcgm_retry_backoff_fail(&g_nvidia_gpu_prepare_backoff);
    goto out;
  }
  g_nvidia_gpu_prepare_backoff = (struct dcgm_retry_backoff){0};

  for (i = 0; i < g_nvidia_gpu_runtime_ndev; i++) {
    struct stats *stats;
    char dev[80];
    unsigned int gid = g_nvidia_gpu_runtime_gpu_ids[i];

    if (gid >= DCGM_MAX_NUM_DEVICES) {
      g_nvidia_gpu_gid_oob_skips++;
      continue;
    }

    snprintf(dev, sizeof(dev), "%d", i);
    stats = get_current_stats(type, dev);
    if (stats == NULL) {
      g_nvidia_gpu_stats_alloc_skips++;
      continue;
    }
    nvidia_gpu_dcgm_row_mark_unseen(&dcgm_data[gid]);
    /* Assumes DCGM GPU id = NVML index, as on GB200 and GH200. */
    nvidia_gpu_nvml_row_shape((int)gid, &dcgm_data[gid]);
    if (nvidia_gpu_collect_dev(stats, &dcgm_data[gid], gid, g_nvidia_gpu_runtime_ndev, delta_us) ==
        0)
      nr++;
  }

out:
  /* No row was refreshed. Every known GPU still shows a row (also when the fetch failed from
   * startup) and carries BACKOFF while prepare waits, else BACKEND_ERROR. */
  if (fail_stage != NVIDIA_GPU_FAIL_NONE) {
    for (i = 0; i < g_nvidia_gpu_runtime_ndev; i++) {
      char dev[16];

      snprintf(dev, sizeof(dev), "%d", i);
      (void)get_current_stats(type, dev);
    }
    stats_type_set_missing_all(type, fail_stage == NVIDIA_GPU_FAIL_BACKOFF
                                         ? STATS_SENTINEL_BACKOFF
                                         : STATS_SENTINEL_BACKEND_ERROR);
    g_nvidia_gpu_fail_counts[fail_stage]++;
  }
  free(dcgm_data);
  /*
   * Do not permanently disable nvidia_gpu on one failed cycle. DCGM profiling can be
   * transiently unavailable (hostengine restart, permission windows, unsupported PROF
   * subset on first attach). Keep the type enabled so later cycles can recover.
   */
  if (nr == 0) {
    if (monitor_release_fail_note(MONITOR_REL_FAIL_NVIDIA_ZERO, monitor_release_log_first_only()))
      monitor_log_warn(
          "nvidia_gpu: no device rows emitted this cycle; stage=%d init=%lu attach=%lu "
          "discover=%lu "
          "group=%lu add=%lu fg=%lu watch=%lu alloc=%lu fetch=%lu gid_oob=%lu stats_null=%lu "
          "(count=%lu)\n",
          fail_stage, g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_DCGM_INIT],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_ATTACH],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_DISCOVERY],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_GROUP_CREATE],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_GROUP_ADD_DEVICE],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_FIELD_GROUP_CREATE],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_WATCH_FIELDS],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_ALLOC],
          g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_FETCH], g_nvidia_gpu_gid_oob_skips,
          g_nvidia_gpu_stats_alloc_skips, monitor_release_fail_count(MONITOR_REL_FAIL_NVIDIA_ZERO));
  } else {
    monitor_release_fail_clear(MONITOR_REL_FAIL_NVIDIA_ZERO);
  }
}

/* SIGHUP and shutdown: drop the DCGM groups and start the next prepare without backoff. The engine
 * stays until process exit (nvidia_gpu_runtime_release via atexit). The NVML+GPM source keeps its
 * own state across a reload. */
static void nvidia_gpu_end(struct stats_type *type)
{
  (void)type;
  nvidia_gpu_runtime_reset_groups();
  g_nvidia_gpu_prepare_backoff = (struct dcgm_retry_backoff){0};
}

/* A reload left nvidia_gpu disabled: stop the DCGM engine st_end kept. */
static void nvidia_gpu_disable(struct stats_type *type)
{
  (void)type;
  nvidia_gpu_runtime_release();
}

struct stats_type nvidia_gpu_stats_type = {
    .st_name = "nvidia_gpu",
    .st_begin = &nvidia_gpu_begin,
    .st_collect = &nvidia_gpu_collect,
    .st_end = &nvidia_gpu_end,
    .st_disable = &nvidia_gpu_disable,
#define X SCHEMA_DEF
    .st_schema_def = JOIN(KEYS),
#undef X
};

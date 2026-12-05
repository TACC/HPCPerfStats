#ifndef NVIDIA_GPU_DCGM_WATCH_H_
#define NVIDIA_GPU_DCGM_WATCH_H_

#include "dcgm_structs.h"
#include "dcgm_watch_policy.h"

enum nvidia_gpu_fail_stage {
  NVIDIA_GPU_FAIL_NONE = 0,
  NVIDIA_GPU_FAIL_DCGM_INIT,
  NVIDIA_GPU_FAIL_ATTACH,
  NVIDIA_GPU_FAIL_DISCOVERY,
  NVIDIA_GPU_FAIL_GROUP_CREATE,
  NVIDIA_GPU_FAIL_GROUP_ADD_DEVICE,
  NVIDIA_GPU_FAIL_FIELD_GROUP_CREATE,
  NVIDIA_GPU_FAIL_WATCH_FIELDS,
  NVIDIA_GPU_FAIL_ALLOC,
  NVIDIA_GPU_FAIL_FETCH,
  NVIDIA_GPU_FAIL_BACKOFF, /* no attempt: prepare is in its retry backoff */
  NVIDIA_GPU_FAIL_STAGE_NR
};

extern unsigned long g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_STAGE_NR];
extern unsigned long g_nvidia_gpu_gid_oob_skips;
extern unsigned long g_nvidia_gpu_stats_alloc_skips;
extern int g_nvidia_gpu_runtime_ndev;
extern dcgmHandle_t g_nvidia_gpu_runtime_handle;
extern dcgmGpuGrp_t g_nvidia_gpu_runtime_group;
extern dcgmFieldGrp_t g_nvidia_gpu_runtime_field_group;
extern unsigned int g_nvidia_gpu_runtime_gpu_ids[];
/* Prepare retry backoff; the collect records a failed fetch and clears it on a good one. */
extern struct dcgm_retry_backoff g_nvidia_gpu_prepare_backoff;

/* 0 when the groups are watched and ready to fetch; -1 with *fail_stage set otherwise (also
 * NVIDIA_GPU_FAIL_BACKOFF for a sample the retry backoff skips). Keeps the session it holds. */
int nvidia_gpu_runtime_prepare(int *fail_stage);
/* Unwatch and destroy the field group, then destroy the GPU group. The session, GPU ids and warmup
 * state stay, so the next prepare reuses the engine. */
void nvidia_gpu_runtime_reset_groups(void);
/* Reset the groups, release the session (last release stops the engine) and forget the GPUs. Runs
 * at process exit (atexit), on an attach or discovery failure and when nvidia_gpu stops using DCGM
 * (st_disable, NVML+GPM source after a reload); st_end keeps the engine. */
void nvidia_gpu_runtime_release(void);

#endif

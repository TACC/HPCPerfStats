/* NVIDIA GPU DCGM watch/setup (groups, field profiles, warmup). */
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include "dcgm_gpu_api.h"
#include "dcgm_session.h"
#include "dcgm_watch_policy.h"
#include "nvidia_gpu.h"
#include "monitor_log.h"
#include "trace.h"
#include "nvidia_gpu_dcgm_compat.h"
#include "nvidia_gpu_dcgm_profiles.h"
#include "nvidia_gpu_dcgm_watch.h"

static int g_last_watch_profile = -1;

unsigned long g_nvidia_gpu_fail_counts[NVIDIA_GPU_FAIL_STAGE_NR];
unsigned long g_nvidia_gpu_gid_oob_skips;
unsigned long g_nvidia_gpu_stats_alloc_skips;
static int g_nvidia_gpu_warmup_done;
static int g_nvidia_gpu_warmup_profile = -1;
static int g_nvidia_gpu_runtime_ready;
static int g_nvidia_gpu_session_held;
int g_nvidia_gpu_runtime_ndev;
dcgmHandle_t g_nvidia_gpu_runtime_handle = (dcgmHandle_t)0;
dcgmGpuGrp_t g_nvidia_gpu_runtime_group = (dcgmGpuGrp_t)NULL;
dcgmFieldGrp_t g_nvidia_gpu_runtime_field_group = (dcgmFieldGrp_t)NULL;
unsigned int g_nvidia_gpu_runtime_gpu_ids[DCGM_MAX_NUM_DEVICES];
struct dcgm_retry_backoff g_nvidia_gpu_prepare_backoff;

#define NVIDIA_DCGM_GPU_LIST_LEGACY_CAP 16

static dcgmReturn_t nvidia_gpu_discover_gpu_ids(dcgmHandle_t h, unsigned int *gpu_ids, int *pndev)
{
  static const int caps[] = {DCGM_MAX_NUM_DEVICES, NVIDIA_DCGM_GPU_LIST_LEGACY_CAP};
  size_t ci;
  dcgmReturn_t rc = DCGM_ST_BADPARAM;

  for (ci = 0; ci < sizeof(caps) / sizeof(caps[0]); ci++) {
    *pndev = caps[ci];
    rc = dcgmGetAllSupportedDevices(h, gpu_ids, pndev);
    if (rc == DCGM_ST_OK)
      return rc;
    if (rc != DCGM_ST_BADPARAM && rc != DCGM_ST_NOT_SUPPORTED)
      return rc;
  }
  for (ci = 0; ci < sizeof(caps) / sizeof(caps[0]); ci++) {
    *pndev = caps[ci];
    rc = dcgmGetEntityGroupEntities(h, DCGM_FE_GPU, (dcgm_field_eid_t *)gpu_ids, pndev, 0);
    if (rc == DCGM_ST_OK)
      return rc;
    if (rc != DCGM_ST_BADPARAM && rc != DCGM_ST_NOT_SUPPORTED)
      return rc;
  }
  for (ci = 0; ci < sizeof(caps) / sizeof(caps[0]); ci++) {
    *pndev = caps[ci];
    rc = dcgmGetEntityGroupEntities(h, DCGM_FE_GPU, (dcgm_field_eid_t *)gpu_ids, pndev,
                                    DCGM_GEGE_FLAG_ONLY_SUPPORTED);
    if (rc == DCGM_ST_OK)
      return rc;
    if (rc != DCGM_ST_BADPARAM && rc != DCGM_ST_NOT_SUPPORTED)
      return rc;
  }
  for (ci = 0; ci < sizeof(caps) / sizeof(caps[0]); ci++) {
    *pndev = caps[ci];
    rc = dcgmGetAllDevices(h, gpu_ids, pndev);
    if (rc == DCGM_ST_OK)
      return rc;
    if (rc != DCGM_ST_BADPARAM && rc != DCGM_ST_NOT_SUPPORTED)
      return rc;
  }
  return rc;
}

static int env_int_or_default(const char *name, int fallback)
{
  const char *v = getenv(name);
  char *end = NULL;
  long parsed;
  if (v == NULL || *v == '\0')
    return fallback;
  parsed = strtol(v, &end, 10);
  if (end == v || *end != '\0')
    return fallback;
  if (parsed < 0)
    return fallback;
  if (parsed > 3600000L)
    return 3600000;
  return (int)parsed;
}

static int nvidia_gpu_warmup_wait_latest_values(dcgmHandle_t dcgm_handle)
{
  int wait_ms = env_int_or_default("HPCPERFSTATS_DCGM_WARMUP_MS", 10000);
  int step_ms = 250;
  dcgmReturn_t rc = DCGM_ST_OK;
  int elapsed;
  if (wait_ms <= 0)
    return 0;
  for (elapsed = 0; elapsed < wait_ms; elapsed += step_ms) {
    rc = dcgmUpdateAllFields(dcgm_handle, 1);
    if (rc == DCGM_ST_OK)
      return 0;
    usleep((useconds_t)step_ms * 1000U);
  }
  ERROR("DCGM warmup wait exhausted (%dms): %s\n", wait_ms, nvidia_gpu_dcgm_err(rc));
  return -1;
}

static int nvidia_gpu_maybe_warmup(dcgmHandle_t dcgm_handle, int watch_profile)
{
  if (g_nvidia_gpu_warmup_done && g_nvidia_gpu_warmup_profile == watch_profile)
    return 0;
  if (nvidia_gpu_warmup_wait_latest_values(dcgm_handle) < 0)
    return -1;
  g_nvidia_gpu_warmup_done = 1;
  g_nvidia_gpu_warmup_profile = watch_profile;
  return 0;
}

void nvidia_gpu_runtime_reset_groups(void)
{
  /* A field group outlives the loop in nvidia_gpu_runtime_watch only once its watch was
   * accepted; the kept engine holds that watch until it is unwatched. */
  if (g_nvidia_gpu_runtime_field_group != (dcgmFieldGrp_t)NULL) {
    (void)dcgmUnwatchFields(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_group,
                            g_nvidia_gpu_runtime_field_group);
    (void)dcgmFieldGroupDestroy(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_field_group);
    g_nvidia_gpu_runtime_field_group = (dcgmFieldGrp_t)NULL;
  }
  if (g_nvidia_gpu_runtime_group != (dcgmGpuGrp_t)NULL) {
    (void)dcgmGroupDestroy(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_group);
    g_nvidia_gpu_runtime_group = (dcgmGpuGrp_t)NULL;
  }
  g_nvidia_gpu_runtime_ready = 0;
}

void nvidia_gpu_runtime_release(void)
{
  nvidia_gpu_runtime_reset_groups();
  if (g_nvidia_gpu_session_held) {
    monitor_dcgm_session_release();
    g_nvidia_gpu_session_held = 0;
  }
  g_nvidia_gpu_runtime_handle = (dcgmHandle_t)0;
  g_nvidia_gpu_runtime_ndev = 0;
  g_nvidia_gpu_warmup_done = 0;
  g_nvidia_gpu_warmup_profile = -1;
}

/* Hold the session (acquired once, then kept across SIGHUP until process exit) and list the GPUs.
 * A failure releases it. */
static int nvidia_gpu_runtime_attach(int *fail_stage)
{
  static int exit_release_registered;
  dcgmReturn_t rc;

  if (!g_nvidia_gpu_session_held) {
    if (dcgm_gpu_dyn_load() < 0) {
      *fail_stage = NVIDIA_GPU_FAIL_DCGM_INIT;
      ERROR("DCGM runtime load failed: %s\n", dcgm_gpu_dyn_last_error());
      return -1;
    }
    rc = monitor_dcgm_session_acquire(&g_nvidia_gpu_runtime_handle);
    if (rc != DCGM_ST_OK || g_nvidia_gpu_runtime_handle == (dcgmHandle_t)0) {
      *fail_stage = NVIDIA_GPU_FAIL_ATTACH;
      ERROR("DCGM attach failed (embedded or 127.0.0.1 hostengine): %s%s\n",
            nvidia_gpu_dcgm_err(rc),
            rc == DCGM_ST_CONNECTION_NOT_VALID ? " (start nv-hostengine on this node?)" : "");
      nvidia_gpu_runtime_release();
      return -1;
    }
    g_nvidia_gpu_session_held = 1;
    /* libdcgm keeps ~200 KiB per embedded stop/start, so only process exit stops the engine. */
    if (!exit_release_registered && atexit(nvidia_gpu_runtime_release) == 0)
      exit_release_registered = 1;
  }
  rc = nvidia_gpu_discover_gpu_ids(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_gpu_ids,
                                   &g_nvidia_gpu_runtime_ndev);
  if (rc != DCGM_ST_OK || g_nvidia_gpu_runtime_ndev <= 0) {
    *fail_stage = NVIDIA_GPU_FAIL_DISCOVERY;
    if (rc != DCGM_ST_OK)
      ERROR("DCGM list devices failed: %s\n", nvidia_gpu_dcgm_err(rc));
    else
      ERROR("DCGM reports no supported GPUs\n");
    nvidia_gpu_runtime_release();
    return -1;
  }
  return 0;
}

/* Create and watch the groups on the held session; a failure resets the groups only. */
static int nvidia_gpu_runtime_watch(int *fail_stage)
{
  dcgmReturn_t rc;
  int i;
  int watch_profile = 0;
  char group_name[] = "gpu_all";

  rc = dcgmGroupCreate(g_nvidia_gpu_runtime_handle, DCGM_GROUP_EMPTY, group_name,
                       &g_nvidia_gpu_runtime_group);
  if (rc != DCGM_ST_OK) {
    *fail_stage = NVIDIA_GPU_FAIL_GROUP_CREATE;
    ERROR("DCGM group creation failed: %s\n", nvidia_gpu_dcgm_err(rc));
    nvidia_gpu_runtime_reset_groups();
    return -1;
  }
  for (i = 0; i < g_nvidia_gpu_runtime_ndev; i++) {
    rc = dcgmGroupAddDevice(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_group,
                            g_nvidia_gpu_runtime_gpu_ids[i]);
    if (rc != DCGM_ST_OK) {
      *fail_stage = NVIDIA_GPU_FAIL_GROUP_ADD_DEVICE;
      ERROR("DCGM group add device gpu_id=%u failed: %s\n", g_nvidia_gpu_runtime_gpu_ids[i],
            nvidia_gpu_dcgm_err(rc));
      nvidia_gpu_runtime_reset_groups();
      return -1;
    }
  }

  {
    int attempt_idx;
    int attempts[NVIDIA_GPU_WATCH_PROFILE_NR];
    int attempt_nr = nvidia_gpu_watch_attempt_order(attempts, g_last_watch_profile);
    int last_attempt = NVIDIA_GPU_WATCH_PROFILE_NR - 1;
    for (attempt_idx = 0; attempt_idx < attempt_nr; attempt_idx++) {
      int attempt = attempts[attempt_idx];
      unsigned int nf = 0;
      const unsigned short *fid = NULL;
      const char *profile_name = NULL;
      struct dcgm_watch_policy pol;

      if (nvidia_gpu_watch_profile_select(attempt, &fid, &nf, &profile_name) < 0 || fid == NULL) {
        *fail_stage = NVIDIA_GPU_FAIL_FIELD_GROUP_CREATE;
        continue;
      }

      rc = dcgmFieldGroupCreate(g_nvidia_gpu_runtime_handle, nf, (unsigned short *)fid,
                                (char *)"hpcperfstats_fields", &g_nvidia_gpu_runtime_field_group);
      if (rc != DCGM_ST_OK) {
        *fail_stage = NVIDIA_GPU_FAIL_FIELD_GROUP_CREATE;
        if (attempt == last_attempt)
          ERROR("DCGM field group creation failed: %s\n", nvidia_gpu_dcgm_err(rc));
        else
          TRACE("DCGM field group creation failed for %s (will retry fallback): %s\n", profile_name,
                nvidia_gpu_dcgm_err(rc));
        continue;
      }

      /* Refresh at the collect interval; 10 s only when none is known (batch client). */
      (void)dcgm_watch_policy_get(10000000LL, &pol);
      rc = dcgmWatchFields(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_group,
                           g_nvidia_gpu_runtime_field_group, pol.update_us, pol.keep_age_s,
                           pol.keep_samples);
      if (rc != DCGM_ST_OK) {
        *fail_stage = NVIDIA_GPU_FAIL_WATCH_FIELDS;
        if (attempt == last_attempt)
          ERROR("DCGM watch fields failed: %s\n", nvidia_gpu_dcgm_err(rc));
        else
          TRACE("DCGM watch fields failed for %s (will retry fallback): %s\n", profile_name,
                nvidia_gpu_dcgm_err(rc));
        /* A rejected profile can leave its non-PROF fields watched. */
        (void)dcgmUnwatchFields(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_group,
                                g_nvidia_gpu_runtime_field_group);
        (void)dcgmFieldGroupDestroy(g_nvidia_gpu_runtime_handle, g_nvidia_gpu_runtime_field_group);
        g_nvidia_gpu_runtime_field_group = (dcgmFieldGrp_t)NULL;
        continue;
      }
      watch_profile = attempt;
      g_last_watch_profile = watch_profile;
      break;
    }
    if (rc != DCGM_ST_OK || g_nvidia_gpu_runtime_field_group == (dcgmFieldGrp_t)NULL) {
      nvidia_gpu_runtime_reset_groups();
      return -1;
    }
  }
  if (watch_profile > 0) {
    const unsigned short *fid = NULL;
    unsigned int nf = 0;
    const char *profile_name = "unknown";
    (void)nvidia_gpu_watch_profile_select(watch_profile, &fid, &nf, &profile_name);
    monitor_log_warn("nvidia_gpu: using DCGM fallback watch profile %s\n", profile_name);
  }
  if (nvidia_gpu_maybe_warmup(g_nvidia_gpu_runtime_handle, watch_profile) < 0) {
    nvidia_gpu_runtime_reset_groups();
    return -1;
  }
  g_nvidia_gpu_runtime_ready = 1;
  return 0;
}

int nvidia_gpu_runtime_prepare(int *fail_stage)
{
  if (g_nvidia_gpu_runtime_ready)
    return 0;
  if (!dcgm_retry_backoff_due(&g_nvidia_gpu_prepare_backoff)) {
    *fail_stage = NVIDIA_GPU_FAIL_BACKOFF;
    return -1;
  }
  if (nvidia_gpu_runtime_attach(fail_stage) == 0 && nvidia_gpu_runtime_watch(fail_stage) == 0)
    return 0;
  dcgm_retry_backoff_fail(&g_nvidia_gpu_prepare_backoff);
  return -1;
}

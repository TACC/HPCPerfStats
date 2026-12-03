/* dcgm_session - process-wide refcounted DCGM host-engine handle. */
#include <string.h>
#include "dcgm_gpu_api.h"
#include "dcgm_session.h"
#include "monitor_log.h"

static int g_dcgm_session_refcount;
static dcgmHandle_t g_dcgm_session_handle;
static int g_dcgm_session_use_disconnect;

/*
 * Embedded modules no nvidia_gpu field needs. The watched fields (nvidia_gpu_dcgm_profiles.c) are
 * DCGM_FI_DEV_* ids 100-252, served by the Core cache manager, and DCGM_FI_PROF_* ids 1002-1016,
 * served by the Profiling module; the monitor calls no health, policy, config, diag, vGPU,
 * introspection or NVSwitch API. Kept: Core (always loaded) and Profiling. On c122-018 the
 * NVSwitch module alone cost 28 core-s/h.
 */
static const dcgmModuleId_t g_dcgm_denied_modules[] = {
    DcgmModuleIdNvSwitch, DcgmModuleIdVGPU,   DcgmModuleIdIntrospect, DcgmModuleIdHealth,
    DcgmModuleIdPolicy,   DcgmModuleIdConfig, DcgmModuleIdDiag};
_Static_assert(sizeof(g_dcgm_denied_modules) <=
                   sizeof(((dcgmStartEmbeddedV2Params_v1 *)NULL)->blackList),
               "deny list larger than dcgmStartEmbeddedV2Params_v1.blackList");

static dcgmReturn_t monitor_dcgm_try_embedded(dcgmHandle_t *outh)
{
  dcgmReturn_t rc;
  dcgmStartEmbeddedV2Params_v1 ep;

  if (outh == NULL)
    return DCGM_ST_BADPARAM;
  memset(&ep, 0, sizeof(ep));
  ep.version = dcgmStartEmbeddedV2Params_version1;
  ep.opMode = DCGM_OPERATION_MODE_AUTO;
  ep.logFile = NULL;
  ep.severity = DcgmLoggingSeverityNone;
  ep.blackListCount = sizeof(g_dcgm_denied_modules) / sizeof(g_dcgm_denied_modules[0]);
  memcpy(ep.blackList, g_dcgm_denied_modules, sizeof(g_dcgm_denied_modules));

  rc = dcgmStartEmbedded_v2(&ep);
  if (rc == DCGM_ST_OK && ep.dcgmHandle != (dcgmHandle_t)0) {
    monitor_log_info("DCGM embedded engine started (v2, %u unused modules denied)\n",
                     ep.blackListCount);
    *outh = ep.dcgmHandle;
    return DCGM_ST_OK;
  }
  /* v2 rejects a params layout that differs from the runtime's (version check). */
  monitor_log_info("DCGM embedded v2 start failed (rc=%d); v1 start loads every module\n", (int)rc);
  return dcgmStartEmbedded(DCGM_OPERATION_MODE_AUTO, outh);
}

static dcgmReturn_t monitor_dcgm_connect_loopback(dcgmHandle_t *outh)
{
  dcgmConnectV2Params_v2 cp;
  char localhost[] = "127.0.0.1";

  if (outh == NULL)
    return DCGM_ST_BADPARAM;
  memset(&cp, 0, sizeof(cp));
  cp.version = dcgmConnectV2Params_version2;
  cp.persistAfterDisconnect = 0;
  cp.timeoutMs = 10000;
  cp.addressIsUnixSocket = 0;
  return dcgmConnect_v2(localhost, &cp, outh);
}

static dcgmReturn_t monitor_dcgm_session_attach_new(dcgmHandle_t *outh, int *use_disconnect)
{
  dcgmReturn_t rc;

  *use_disconnect = 0;
  *outh = (dcgmHandle_t)0;

  rc = monitor_dcgm_try_embedded(outh);
  if (rc == DCGM_ST_OK && *outh != (dcgmHandle_t)0)
    return DCGM_ST_OK;

  /*
   * Embedded failed. Re-init then try loopback hostengine. Safe only while no
   * other monitor consumer holds the shared session (refcount must be 0).
   */
  (void)dcgmShutdown();
  rc = dcgmInit();
  if (rc != DCGM_ST_OK)
    return rc;

  rc = monitor_dcgm_connect_loopback(outh);
  if (rc == DCGM_ST_OK && *outh != (dcgmHandle_t)0) {
    *use_disconnect = 1;
    return DCGM_ST_OK;
  }

  (void)dcgmShutdown();
  return (rc != DCGM_ST_OK) ? rc : DCGM_ST_INIT_ERROR;
}

dcgmReturn_t monitor_dcgm_session_acquire(dcgmHandle_t *outh)
{
  dcgmReturn_t rc;
  int use_disconnect;

  if (outh == NULL)
    return DCGM_ST_BADPARAM;

  if (g_dcgm_session_refcount > 0 && g_dcgm_session_handle != (dcgmHandle_t)0) {
    g_dcgm_session_refcount++;
    *outh = g_dcgm_session_handle;
    return DCGM_ST_OK;
  }

  rc = dcgmInit();
  if (rc != DCGM_ST_OK)
    return rc;

  rc = monitor_dcgm_session_attach_new(outh, &use_disconnect);
  if (rc != DCGM_ST_OK || *outh == (dcgmHandle_t)0) {
    (void)dcgmShutdown();
    *outh = (dcgmHandle_t)0;
    return (rc != DCGM_ST_OK) ? rc : DCGM_ST_INIT_ERROR;
  }

  g_dcgm_session_handle = *outh;
  g_dcgm_session_use_disconnect = use_disconnect;
  g_dcgm_session_refcount = 1;
  return DCGM_ST_OK;
}

void monitor_dcgm_session_release(void)
{
  if (g_dcgm_session_refcount <= 0)
    return;

  g_dcgm_session_refcount--;
  if (g_dcgm_session_refcount > 0)
    return;

  if (g_dcgm_session_handle != (dcgmHandle_t)0) {
    if (g_dcgm_session_use_disconnect)
      (void)dcgmDisconnect(g_dcgm_session_handle);
    else
      (void)dcgmStopEmbedded(g_dcgm_session_handle);
  }
  (void)dcgmShutdown();
  g_dcgm_session_handle = (dcgmHandle_t)0;
  g_dcgm_session_use_disconnect = 0;
}

#ifdef DCGM_SESSION_TEST
void monitor_dcgm_session_test_reset(void)
{
  g_dcgm_session_refcount = 0;
  g_dcgm_session_handle = (dcgmHandle_t)0;
  g_dcgm_session_use_disconnect = 0;
}

int monitor_dcgm_session_test_refcount(void)
{
  return g_dcgm_session_refcount;
}
#endif

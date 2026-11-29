#ifndef DCGM_SESSION_H
#define DCGM_SESSION_H

#include "dcgm_structs.h"

/*
 * Process-wide refcounted DCGM session (the nvidia_gpu DCGM path is its only user).
 *
 * After the first successful acquire: dcgmInit + embedded or loopback host-engine.
 * Later acquires return the same handle. Only the last release may StopEmbedded /
 * Disconnect and dcgmShutdown - never tear down while another consumer still holds
 * a ref (avoids NVRM free_os_event races and repeated libdcgm lshw -json spawns).
 */
dcgmReturn_t monitor_dcgm_session_acquire(dcgmHandle_t *outh);
void monitor_dcgm_session_release(void);

#ifdef DCGM_SESSION_TEST
/* Force-clear shared state between unit-test cases (not for production). */
void monitor_dcgm_session_test_reset(void);
int monitor_dcgm_session_test_refcount(void);
#endif

#endif

"""Shared constants for pipeline E2E (ingest + browser phases)."""

# Deterministic API key raw value (64 hex chars = token_hex(32) shape).
PIPELINE_E2E_API_RAW_KEY = "a" * 64

PIPELINE_E2E_JID = "pipeline_e2e_j01"

PIPELINE_E2E_USERNAME = "pipeline_e2e_user"

PIPELINE_E2E_HOST_SHORT = "node001"

# x86 direct-perf jobs (one host each): vendor -> (jid, host short name).
PIPELINE_E2E_X86_JOBS = {
    "intel": ("pipeline_e2e_x86_intel", "node001i"),
    "amd": ("pipeline_e2e_x86_amd", "node001a"),
}

# x86 host with an archived cpu_counter_mode fit banner (its own job):
# (jid, host short name).
PIPELINE_E2E_X86_FIT_JOB = ("pipeline_e2e_x86_intel_fit", "node001f")

# x86 and Grace hosts in cpu_counter_mode reduced with PMU_CONTENDED samples
# (one job each): (jid, host short name).
PIPELINE_E2E_X86_REDUCED_JOB = ("pipeline_e2e_x86_intel_reduced", "node001r")
PIPELINE_E2E_GRACE_REDUCED_JOB = ("pipeline_e2e_grace_reduced", "node001g")

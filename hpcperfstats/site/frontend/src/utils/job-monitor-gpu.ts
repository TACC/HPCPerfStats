import { jobMonitorGpuRetrieve } from "@/api/generated/monitor/monitor";
import { orvalResponseData } from "@/api/orval-response";
import type { JobMonitorRow } from "@/types/view-models";

const JOB_MONITOR_GPU_SORT_KEYS = new Set([
  "gpu_active_percentage",
  "gpu_count_total",
  "gpu_active_total",
]);

export const JOB_MONITOR_GPU_NO_DATA_ROW = {
  gpu_count_total: null,
  gpu_active_total: null,
  gpu_active_percentage: null,
  gpuLoadingState: "no_data",
};

type JobMonitorGpuApiResponse = {
  has_data?: unknown;
  gpu_count_total?: unknown;
  gpu_active_total?: unknown;
  gpu_active_percentage?: unknown;
  username?: unknown;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object";
}

function gpuPatchFromResponse(gpuRes: unknown): Record<string, unknown> {
  const gpu = (isRecord(gpuRes) ? gpuRes : {}) as JobMonitorGpuApiResponse;
  if (gpu.has_data === true) {
    return {
      gpu_count_total: gpu.gpu_count_total,
      gpu_active_total: gpu.gpu_active_total,
      gpu_active_percentage: gpu.gpu_active_percentage,
      gpuLoadingState: "loaded",
    };
  }
  return JOB_MONITOR_GPU_NO_DATA_ROW;
}

async function fetchJobMonitorGpuPatchForUsername(
  username: string,
  days: number | undefined,
): Promise<Record<string, unknown>> {
  if (!username) {
    return JOB_MONITOR_GPU_NO_DATA_ROW;
  }
  try {
    const gpuRes = orvalResponseData(await jobMonitorGpuRetrieve({ username, days }));
    return gpuPatchFromResponse(gpuRes);
  } catch {
    return JOB_MONITOR_GPU_NO_DATA_ROW;
  }
}

/**
 * Most usernames per batch request; keeps the GET URL well under nginx's
 * default 8 KiB header buffer, past which nginx answers HTTP 414.
 */
export const JOB_MONITOR_GPU_USERNAMES_PER_REQUEST = 100;

/**
 * Batch GPU rollup via the ``usernames`` query param, one request per chunk of
 * JOB_MONITOR_GPU_USERNAMES_PER_REQUEST names. Users of a failed chunk, or
 * missing from its response, get the no-data patch.
 */
export async function fetchJobMonitorGpuPatches(
  rows: Array<{ username?: string }>,
  days: number | undefined,
): Promise<Map<string, Record<string, unknown>>> {
  const usernames = rows.map((row) => String(row.username || "")).filter(Boolean);
  if (usernames.length === 0) {
    return new Map();
  }

  if (usernames.length === 1) {
    const patch = await fetchJobMonitorGpuPatchForUsername(usernames[0], days);
    return new Map([[usernames[0], patch]]);
  }

  const patches = new Map<string, Record<string, unknown>>();
  // Chunks run one at a time so a large user list never puts several rollup
  // requests on the web workers at once.
  for (let start = 0; start < usernames.length; start += JOB_MONITOR_GPU_USERNAMES_PER_REQUEST) {
    const chunk = usernames.slice(start, start + JOB_MONITOR_GPU_USERNAMES_PER_REQUEST);
    for (const username of chunk) patches.set(username, JOB_MONITOR_GPU_NO_DATA_ROW);
    try {
      const batchRes = orvalResponseData(
        await jobMonitorGpuRetrieve({ usernames: chunk.join(","), days }),
      );
      // A one-name chunk gets the single-user object instead of ``results``.
      const results =
        isRecord(batchRes) && Array.isArray(batchRes.results) ? batchRes.results : [batchRes];
      for (const row of results) {
        const username = isRecord(row) ? String(row.username || "") : "";
        if (patches.has(username)) patches.set(username, gpuPatchFromResponse(row));
      }
    } catch {
      // No per-user retry: one request per user floods the API.
    }
  }
  return patches;
}

export function mergeJobMonitorGpuPatches(
  prev: JobMonitorRow[],
  patches: Map<string, Record<string, unknown>>,
): JobMonitorRow[] {
  if (patches.size === 0) return prev;
  return prev.map((row) => {
    const username = String(row.username ?? "");
    const patch = patches.get(username);
    if (!patch) return row;
    return { ...row, ...patch };
  });
}

export function jobMonitorSortComparable(row: JobMonitorRow, key: string): string | number {
  if (key === "username") {
    return String(row.username || "").toLowerCase();
  }
  if (JOB_MONITOR_GPU_SORT_KEYS.has(key)) {
    if (row.gpuLoadingState === "loading") return Number.NEGATIVE_INFINITY;
    const v = row[key];
    if (v === null || v === undefined || v === "") return Number.NEGATIVE_INFINITY;
    const n = Number(v);
    return Number.isFinite(n) ? n : Number.NEGATIVE_INFINITY;
  }
  return Number(row[key] ?? 0);
}

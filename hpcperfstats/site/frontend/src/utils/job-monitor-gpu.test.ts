import { describe, expect, it, vi } from "vitest";
import {
  JOB_MONITOR_GPU_NO_DATA_ROW,
  fetchJobMonitorGpuPatches,
  jobMonitorSortComparable,
  mergeJobMonitorGpuPatches,
} from "./job-monitor-gpu";

vi.mock("@/api/generated/monitor/monitor", () => ({
  jobMonitorGpuRetrieve: vi.fn(),
}));

import { orvalOkEnvelope } from "@test/vitest/test-utils/orval-envelope";
import { jobMonitorGpuRetrieve } from "@/api/generated/monitor/monitor";

describe("mergeJobMonitorGpuPatches", () => {
  it("applies all username patches in one pass", () => {
    const prev = [
      { username: "alice", gpuLoadingState: "loading" },
      { username: "bob", gpuLoadingState: "loading" },
    ];
    const patches = new Map<string, Record<string, unknown>>([
      ["alice", { gpu_count_total: 2, gpuLoadingState: "loaded" }],
      ["bob", JOB_MONITOR_GPU_NO_DATA_ROW],
    ]);
    const next = mergeJobMonitorGpuPatches(prev, patches);
    expect(next[0].gpu_count_total).toBe(2);
    expect(next[0].gpuLoadingState).toBe("loaded");
    expect(next[1].gpuLoadingState).toBe("no_data");
  });
});

describe("fetchJobMonitorGpuPatches", () => {
  it("uses batch usernames param for multiple rows", async () => {
    vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
      orvalOkEnvelope({
      results: [
        { username: "a", has_data: false },
        { username: "b", has_data: false },
      ],
      }),
    );
    const patches = await fetchJobMonitorGpuPatches(
      [{ username: "a" }, { username: "b" }],
      30,
    );
    expect(patches.size).toBe(2);
    expect(jobMonitorGpuRetrieve).toHaveBeenCalledTimes(1);
    expect(jobMonitorGpuRetrieve).toHaveBeenCalledWith({
      usernames: "a,b",
      days: 30,
    });
  });
});

describe("jobMonitorSortComparable", () => {
  it("treats loading GPU columns as negative infinity", () => {
    const row = { gpuLoadingState: "loading", gpu_count_total: 99 };
    expect(jobMonitorSortComparable(row, "gpu_count_total")).toBe(
      Number.NEGATIVE_INFINITY,
    );
  });

  it("parses numeric GPU columns when loaded", () => {
    const row = {
      gpuLoadingState: "loaded",
      gpu_active_percentage: "12.5",
    };
    expect(jobMonitorSortComparable(row, "gpu_active_percentage")).toBe(12.5);
  });
});

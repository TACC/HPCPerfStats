import { describe, expect, it, vi } from "vitest";
import {
  JOB_MONITOR_GPU_NO_DATA_ROW,
  JOB_MONITOR_GPU_USERNAMES_PER_REQUEST,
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

  // Linux caps usernames at 32 bytes; half of nginx's default 8 KiB header
  // buffer leaves room for the request line and other headers.
  const MAX_USERNAME = 32;
  const URL_BYTE_BUDGET = 4096;
  const manyUsernames = (n: number) =>
    Array.from({ length: n }, (_, i) => `u${i}`.padEnd(MAX_USERNAME, "x"));
  const requestedUsernames = (call: unknown[]) =>
    String((call[0] as { usernames: string }).usernames).split(",");

  it("splits 800 users into chunked requests whose URLs stay under the byte budget", async () => {
    const { getJobMonitorGpuRetrieveUrl } = await vi.importActual<
      typeof import("@/api/generated/monitor/monitor")
    >("@/api/generated/monitor/monitor");
    vi.mocked(jobMonitorGpuRetrieve).mockReset();
    vi.mocked(jobMonitorGpuRetrieve).mockImplementation(async (params) =>
      orvalOkEnvelope({
        results: String(params?.usernames)
          .split(",")
          .map((username) => ({ username, has_data: true, gpu_count_total: 4 })),
      }) as never,
    );
    const usernames = manyUsernames(800);

    const patches = await fetchJobMonitorGpuPatches(
      usernames.map((username) => ({ username })),
      30,
    );

    const calls = vi.mocked(jobMonitorGpuRetrieve).mock.calls;
    expect(calls).toHaveLength(Math.ceil(800 / JOB_MONITOR_GPU_USERNAMES_PER_REQUEST));
    for (const call of calls) {
      expect(requestedUsernames(call).length).toBeLessThanOrEqual(
        JOB_MONITOR_GPU_USERNAMES_PER_REQUEST,
      );
      const url = getJobMonitorGpuRetrieveUrl(call[0]);
      expect(new TextEncoder().encode(url).length).toBeLessThan(URL_BYTE_BUDGET);
    }
    expect(calls.flatMap(requestedUsernames)).toEqual(usernames);
    expect(patches.size).toBe(800);
    expect(patches.get(usernames[799])?.gpuLoadingState).toBe("loaded");
  });

  it("marks only a failed chunk's users as no data and sends no per-user requests", async () => {
    vi.mocked(jobMonitorGpuRetrieve).mockReset();
    vi.mocked(jobMonitorGpuRetrieve).mockImplementation(async (params) => {
      const names = String(params?.usernames).split(",");
      if (names.includes("u100".padEnd(MAX_USERNAME, "x"))) {
        throw new Error("HTTP 502");
      }
      return orvalOkEnvelope({
        results: names.map((username) => ({ username, has_data: true, gpu_count_total: 2 })),
      }) as never;
    });
    const usernames = manyUsernames(250);

    const patches = await fetchJobMonitorGpuPatches(
      usernames.map((username) => ({ username })),
      30,
    );

    const calls = vi.mocked(jobMonitorGpuRetrieve).mock.calls;
    expect(calls).toHaveLength(3);
    for (const call of calls) {
      expect(call[0]).not.toHaveProperty("username");
    }
    expect(patches.size).toBe(250);
    usernames.forEach((username, i) => {
      const failed = i >= 100 && i < 200;
      expect(patches.get(username)).toEqual(
        failed ? JOB_MONITOR_GPU_NO_DATA_ROW : expect.objectContaining({ gpuLoadingState: "loaded" }),
      );
    });
  });

  it("marks users missing from a successful chunk response as no data", async () => {
    vi.mocked(jobMonitorGpuRetrieve).mockReset();
    vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
      orvalOkEnvelope({ results: [{ username: "a", has_data: false }] }),
    );

    const patches = await fetchJobMonitorGpuPatches([{ username: "a" }, { username: "b" }], 30);

    expect(patches.get("b")).toEqual(JOB_MONITOR_GPU_NO_DATA_ROW);
  });

  it("reads the single-user object returned for a one-name trailing chunk", async () => {
    vi.mocked(jobMonitorGpuRetrieve).mockReset();
    vi.mocked(jobMonitorGpuRetrieve).mockImplementation(async (params) => {
      const names = String(params?.usernames).split(",");
      return orvalOkEnvelope(
        names.length === 1
          ? { username: names[0], has_data: true, gpu_count_total: 1 }
          : { results: names.map((username) => ({ username, has_data: false })) },
      ) as never;
    });
    const usernames = manyUsernames(JOB_MONITOR_GPU_USERNAMES_PER_REQUEST + 1);

    const patches = await fetchJobMonitorGpuPatches(
      usernames.map((username) => ({ username })),
      30,
    );

    expect(jobMonitorGpuRetrieve).toHaveBeenCalledTimes(2);
    expect(patches.get(usernames.at(-1)!)?.gpuLoadingState).toBe("loaded");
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

import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { usePowerEfficiencySection } from "./use-power-efficiency";

vi.mock("@/api/generated/monitor/monitor", () => ({
  usePowerEfficiencyRetrieve: vi.fn(),
}));

import { usePowerEfficiencyRetrieve } from "@/api/generated/monitor/monitor";

type RetrieveResult = ReturnType<typeof usePowerEfficiencyRetrieve>;

function mockRetrieve(overrides: Partial<Record<string, unknown>>) {
  vi.mocked(usePowerEfficiencyRetrieve).mockReturnValue({
    data: undefined,
    error: null,
    isLoading: false,
    isFetching: false,
    refetch: vi.fn(),
    ...overrides,
  } as unknown as RetrieveResult);
}

const SUMMARY = { section: "summary", days: 30, totals: { jobs: 3 } };

describe("usePowerEfficiencySection", () => {
  afterEach(() => {
    vi.mocked(usePowerEfficiencyRetrieve).mockReset();
  });

  it("requests one section with the window and bucket and keeps previous data", () => {
    mockRetrieve({ data: SUMMARY });

    const { result } = renderHook(() =>
      usePowerEfficiencySection("summary", { days: 30, bucket: "auto", enabled: true }),
    );

    expect(usePowerEfficiencyRetrieve).toHaveBeenCalledWith(
      { section: "summary", days: 30, bucket: "auto" },
      expect.objectContaining({
        query: expect.objectContaining({
          enabled: true,
          placeholderData: expect.any(Function),
        }),
      }),
    );
    expect(result.current.data?.totals.jobs).toBe(3);
    expect(result.current.initialLoading).toBe(false);
    expect(result.current.sectionBusy).toBe(false);
  });

  it("does not fetch a lazy section until enabled and reports no loading while off", () => {
    mockRetrieve({ isLoading: true });

    const { result } = renderHook(() =>
      usePowerEfficiencySection("indicators", { days: 7, bucket: "week", enabled: false }),
    );

    expect(usePowerEfficiencyRetrieve).toHaveBeenCalledWith(
      { section: "indicators", days: 7, bucket: "week" },
      expect.objectContaining({ query: expect.objectContaining({ enabled: false }) }),
    );
    expect(result.current.initialLoading).toBe(false);
    expect(result.current.data).toBeNull();
  });

  it("reports initialLoading on first fetch and sectionBusy on refetch with data", () => {
    mockRetrieve({ isLoading: true, isFetching: true });
    const first = renderHook(() =>
      usePowerEfficiencySection("summary", { days: 30, bucket: "auto", enabled: true }),
    );
    expect(first.result.current.initialLoading).toBe(true);
    expect(first.result.current.sectionBusy).toBe(false);

    mockRetrieve({ data: SUMMARY, isFetching: true });
    const refetch = renderHook(() =>
      usePowerEfficiencySection("summary", { days: 60, bucket: "auto", enabled: true }),
    );
    expect(refetch.result.current.initialLoading).toBe(false);
    expect(refetch.result.current.sectionBusy).toBe(true);
  });

  it("ignores a body of another section", () => {
    mockRetrieve({ data: SUMMARY });

    const { result } = renderHook(() =>
      usePowerEfficiencySection("precision", { days: 30, bucket: "auto", enabled: true }),
    );

    expect(result.current.data).toBeNull();
  });

  it("maps a failed request to its server message", () => {
    mockRetrieve({ error: new Error("Staff access required") });

    const { result } = renderHook(() =>
      usePowerEfficiencySection("summary", { days: 30, bucket: "auto", enabled: true }),
    );

    expect(result.current.error).toBe("Staff access required");
  });
});

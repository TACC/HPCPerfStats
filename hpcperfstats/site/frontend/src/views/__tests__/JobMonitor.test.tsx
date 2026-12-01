import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import JobMonitor from "../JobMonitor";
import { useJobMonitorQuery } from "@/hooks/use-job-monitor";
import { jobMonitorGpuRetrieve } from "@/api/generated/monitor/monitor";
import { orvalOkEnvelope } from "@test/vitest/test-utils/orval-envelope";
import { renderWithProviders } from "@test/vitest/test-utils/render-with-providers";
import { expectSinglePageState } from "@test/vitest/test-utils/page-state";

vi.mock("@/hooks/use-job-monitor", () => ({
  useJobMonitorQuery: vi.fn(),
}));

vi.mock("@/api/generated/monitor/monitor", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/generated/monitor/monitor")>();
  return {
    ...actual,
    jobMonitorGpuRetrieve: vi.fn(),
  };
});

function setJobMonitorQueryMock(
  overrides: Partial<ReturnType<typeof useJobMonitorQuery>> = {},
) {
  vi.mocked(useJobMonitorQuery).mockReturnValue({
    data: null,
    error: null,
    initialLoading: false,
    tableBusy: false,
    loading: false,
    fetching: false,
    refetch: vi.fn(),
    ...overrides,
  });
}

describe("JobMonitor", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.mocked(useJobMonitorQuery).mockReset();
    vi.mocked(jobMonitorGpuRetrieve).mockReset();
  });

  beforeEach(() => {
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
      configurable: true,
      value: 480,
    });
    Object.defineProperty(HTMLElement.prototype, "offsetWidth", {
      configurable: true,
      value: 1024,
    });
  });

  it("renders GPU columns and shows N/A when GPU data is missing", async () => {
    setJobMonitorQueryMock({
      data: {
        window_days: 30,
        results: [
          {
            username: "alice",
            total_jobs: 20,
            failed_jobs: 2,
            failed_rate: 10,
            timedout_jobs: 1,
            timedout_rate: 5,
          },
        ],
      },
    });
    vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
      orvalOkEnvelope({
        username: "alice",
        gpu_count_total: null,
        gpu_active_total: null,
        gpu_active_percentage: null,
        has_data: false,
      }),
    );

    renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "alice" })).toBeInTheDocument();
    });

    expect(screen.getByText("Total GPUs Allocated")).toBeInTheDocument();
    expect(screen.getByText("Number of GPUs Active")).toBeInTheDocument();
    expect(screen.getByText("Percentage of GPUs Active")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getAllByText("N/A")).toHaveLength(3);
    });
  });

  it("renders GPU summary values when per-user GPU data is available", async () => {
    setJobMonitorQueryMock({
      data: {
        window_days: 14,
        results: [
          {
            username: "bob",
            total_jobs: 40,
            failed_jobs: 4,
            failed_rate: 10,
            timedout_jobs: 2,
            timedout_rate: 5,
          },
        ],
      },
    });
    vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
      orvalOkEnvelope({
      username: "bob",
      gpu_count_total: 8,
      gpu_active_total: 4,
      gpu_active_percentage: 50,
      has_data: true,
      }),
    );

    renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(screen.getByText("bob")).toBeInTheDocument();
    });
    const row = await waitFor(() => {
      const link = screen.getByRole("link", { name: "bob" });
      return link.closest("tr");
    });
    expect(within(row!).getByText("8.00")).toBeInTheDocument();
    expect(within(row!).getByText("50.00%")).toBeInTheDocument();
    expect(within(row!).getAllByText("4.00").length).toBeGreaterThanOrEqual(1);
  });

  it("shows an empty-state row when no users match the monitor window", async () => {
    setJobMonitorQueryMock({
      data: {
        window_days: 30,
        results: [],
      },
    });

    renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(
        screen.getByText(/no jobs found in the selected time window/i),
      ).toBeInTheDocument();
    });
  });

  it("shows an error banner when the monitor API fails", async () => {
    setJobMonitorQueryMock({
      error: "Monitor API down",
    });

    renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(
        screen.getByText(/error loading job monitor data: monitor api down/i),
      ).toBeInTheDocument();
    });
  });

  it("skips GPU fetch while monitor query is still refetching", async () => {
    setJobMonitorQueryMock({
      fetching: true,
      data: {
        window_days: 30,
        results: [
          { username: "alice", total_jobs: 10, failed_jobs: 1, failed_rate: 10 },
        ],
      },
    });

    renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(jobMonitorGpuRetrieve).not.toHaveBeenCalled();
    });
  });

  it("skips GPU fetch when monitor payload window_days lags local windowDays", async () => {
    let monitorPayload = {
      window_days: 30,
      results: [
        { username: "alice", total_jobs: 10, failed_jobs: 1, failed_rate: 10 },
      ],
    };

    vi.mocked(useJobMonitorQuery).mockImplementation((days?: number) => {
      const requestedDays = days ?? 30;
      const pendingWindow = requestedDays !== monitorPayload.window_days;
      return {
        data: monitorPayload,
        error: null,
        initialLoading: false,
        tableBusy: pendingWindow,
        loading: false,
        fetching: pendingWindow,
        refetch: vi.fn(),
      };
    });
    vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
      orvalOkEnvelope({
        username: "alice",
        has_data: false,
      }),
    );

    const user = userEvent.setup();
    const { rerender } = renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(jobMonitorGpuRetrieve).toHaveBeenCalledTimes(1);
    });
    vi.mocked(jobMonitorGpuRetrieve).mockClear();

    await user.clear(screen.getByLabelText(/window \(days\)/i));
    await user.type(screen.getByLabelText(/window \(days\)/i), "14");
    await user.click(screen.getByRole("button", { name: /apply/i }));

    await waitFor(() => {
      expect(jobMonitorGpuRetrieve).not.toHaveBeenCalled();
    });

    monitorPayload = {
      window_days: 14,
      results: [
        { username: "alice", total_jobs: 10, failed_jobs: 1, failed_rate: 10 },
      ],
    };
    rerender(<JobMonitor />);

    await waitFor(() => {
      expect(jobMonitorGpuRetrieve).toHaveBeenCalledTimes(1);
    });
    expect(jobMonitorGpuRetrieve).toHaveBeenCalledWith({
      username: "alice",
      days: 14,
    });
  });

  it("loads GPU data with one batch API call for multiple users", async () => {
    setJobMonitorQueryMock({
      data: {
        window_days: 30,
        results: [
          { username: "alice", total_jobs: 10, failed_jobs: 1, failed_rate: 10 },
          { username: "bob", total_jobs: 20, failed_jobs: 2, failed_rate: 10 },
          { username: "carol", total_jobs: 30, failed_jobs: 3, failed_rate: 10 },
        ],
      },
    });
    vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
      orvalOkEnvelope({
        results: [
          { username: "alice", has_data: false },
          { username: "bob", has_data: false },
          { username: "carol", has_data: false },
        ],
      }),
    );

    renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(jobMonitorGpuRetrieve).toHaveBeenCalledTimes(1);
    });
    expect(jobMonitorGpuRetrieve).toHaveBeenCalledWith({
      usernames: "alice,bob,carol",
      days: 30,
    });
  });

  it("keeps sort headers available while tableBusy", async () => {
    setJobMonitorQueryMock({
      tableBusy: true,
      data: {
        window_days: 30,
        results: [
          {
            username: "alice",
            total_jobs: 20,
            failed_jobs: 2,
            failed_rate: 10,
            timedout_jobs: 1,
            timedout_rate: 5,
          },
        ],
      },
    });
    vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
      orvalOkEnvelope({
        username: "alice",
        has_data: false,
      }),
    );

    renderWithProviders(<JobMonitor />);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /User/i })).toBeInTheDocument();
    });
    const tableWrapper = screen.getByRole("button", { name: /User/i }).closest("[aria-busy]");
    expect(tableWrapper).toHaveAttribute("aria-busy", "true");
    expect(tableWrapper?.className).not.toContain("pointer-events-none");
  });

  describe("smoke harness hooks", () => {
    it("is ready with per-user total_jobs exposed by test id", async () => {
      setJobMonitorQueryMock({
        data: {
          window_days: 30,
          results: [{ username: "alice", total_jobs: 20, failed_jobs: 2, failed_rate: 10 }],
        },
      });
      vi.mocked(jobMonitorGpuRetrieve).mockResolvedValue(
        orvalOkEnvelope({ username: "alice", has_data: false }),
      );
      const view = renderWithProviders(<JobMonitor />);
      await waitFor(() => expectSinglePageState(view.container, "ready"));
      const row = screen.getByTestId("job-monitor-row");
      expect(within(row).getByTestId("job-monitor-username")).toHaveTextContent("alice");
      expect(within(row).getByTestId("job-monitor-total-jobs")).toHaveTextContent("20.00");
    });

    it("is empty when the window has no qualifying users", async () => {
      setJobMonitorQueryMock({ data: { window_days: 30, results: [] } });
      const view = renderWithProviders(<JobMonitor />);
      await waitFor(() => expectSinglePageState(view.container, "empty"));
      expect(screen.getByTestId("job-monitor-empty")).toBeInTheDocument();
    });

    it.each([
      ["loading", { initialLoading: true }],
      ["error", { error: "Monitor failed" }],
    ] as const)("marks data-page-state=%s", (state, overrides) => {
      setJobMonitorQueryMock(overrides);
      const view = renderWithProviders(<JobMonitor />);
      expectSinglePageState(view.container, state);
    });
  });
});

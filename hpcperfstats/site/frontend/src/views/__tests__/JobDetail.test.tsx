import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import JobDetail from "../JobDetail";
import {
  jobPlotEntryEqual,
  jobPlotStatesEqual,
  mergeProgressiveJobPlotsState,
} from "@/utils/job-detail-plots";
import { useJobDetailQuery } from "@/hooks/use-job-detail";
import { useJobPlotsQuery } from "@/hooks/use-job-plots";
import { axeSeriousViolations } from "@test/vitest/axe-test-utils";
import { nextNavigationMock, resetNextNavigationMock } from "@test/vitest/test-utils/next-navigation-state";
import { renderWithProviders } from "@test/vitest/test-utils/render-with-providers";
import { VALID_BOKEH_JSON_ITEM } from "@test/vitest/test-utils/bokeh-fixtures";
import {
  createEmptyJobPlotsState,
  plotsStateFromBatchResponse,
} from "@/utils/job-detail-plots";
import { replaceTabInHistory } from "@/utils/replace-tab-history";
import {
  captureJobDetailPrintBokehSnapshots,
  disposeJobDetailPrintBokehTargets,
} from "@/utils/job-detail-print-snapshot";
import { expectSinglePageState } from "@test/vitest/test-utils/page-state";

/** When true, print readiness treats every scoped plot as settled (jsdom has no Bokeh layout). */
const printTestFlags = vi.hoisted(() => ({ settleAllPrintPlots: false }));

vi.mock("@/utils/replace-tab-history", () => ({
  replaceTabInHistory: vi.fn(),
}));

vi.mock("@/hooks/use-job-detail", () => ({
  useJobDetailQuery: vi.fn(),
}));

vi.mock("@/hooks/use-job-plots", () => ({
  useJobPlotsQuery: vi.fn(),
}));

vi.mock("../../bokehInit", () => ({
  ensureBokehLoaded: vi.fn(() => Promise.resolve(globalThis.window?.Bokeh)),
}));

vi.mock("@/utils/job-detail-print", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/utils/job-detail-print")>();
  return {
    ...actual,
    isPrintScopedPlotSettled: (
      opts: Parameters<typeof actual.isPrintScopedPlotSettled>[0],
    ) =>
      printTestFlags.settleAllPrintPlots
        ? !opts.loading
        : actual.isPrintScopedPlotSettled(opts),
  };
});

vi.mock("@/utils/job-detail-print-snapshot", () => ({
  captureJobDetailPrintBokehSnapshots: vi.fn(() => ({
    "job-mscript-12345":
      "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
    "job-roofline-12345":
      "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  })),
  disposeJobDetailPrintBokehTargets: vi.fn(),
  waitForPrintBokehCanvases: vi.fn(() => Promise.resolve()),
  jobDetailPrintBokehTargetIds: (pk: string) => [
    `job-mscript-${pk}`,
    `job-roofline-${pk}`,
    `job-gpu-roofline-${pk}`,
    `job-multiprecision-cpu-${pk}`,
    `job-multiprecision-gpu-${pk}`,
  ],
}));

const performanceReady = {
  label: "Metrics & Plots available",
  tone: "success",
  aria_label: "Metrics & Plots available",
  sort_rank: 0,
};

const minimalJobDetailResponse = {
  job_data: {
    jid: 12345,
    username: "testuser",
    account: "testacct",
    start_time: "2024-01-01T00:00:00Z",
    end_time: "2024-01-01T01:00:00Z",
    runtime: 3600,
    timelimit: 7200,
    queue: "normal",
    jobname: "testjob",
    state: "COMPLETED",
    ncores: 32,
    nhosts: 2,
    performance: performanceReady,
  },
  host_list: [],
  fsio: {},
  xalt_data: {},
  schema: {},
  client_url: null,
  server_url: null,
  gpu_active: null,
  gpu_utilization_max: null,
  gpu_utilization_mean: null,
  gpu_count: null,
  multiprecision_cpu_plot_item: null,
  multiprecision_cpu_unavailable_reason:
    "Missing CPU busy-ops mix metrics in job metrics (need positive avg_fp64_instr / avg_fp32_instr / avg_fp16_instr / avg_arm_int16_ops / avg_arm_int8_ops shares).",
  multiprecision_gpu_plot_item: null,
  multiprecision_gpu_unavailable_reason:
    "Missing GPU busy-pipe mix counters in host_data (no renderable precision mix rows).",
  metrics_list: [],
  proc_list: [],
};

/** Batch payload from `GET .../plots/?progressive=1` when all plots are ready. */
const minimalBatchPlotsResponse = {
  status: "ready",
  progressive: true,
  loading_plots: [],
  mscript: "",
  mdiv: "",
  mplot_item: null,
  mplot_unavailable_reason: null,
  rscript: "",
  rdiv: "",
  rplot_item: null,
  rplot_unavailable_reason: null,
  grscript: "",
  grdiv: "",
  grplot_item: null,
  grplot_unavailable_reason: null,
  grplot_bw_axis: null,
};

function batchPlotsResponseWithRoots() {
  return {
    ...minimalBatchPlotsResponse,
    mplot_item: VALID_BOKEH_JSON_ITEM,
    rplot_item: VALID_BOKEH_JSON_ITEM,
    grplot_item: VALID_BOKEH_JSON_ITEM,
  };
}
function setJobDetailQueryMock(
  overrides: Partial<ReturnType<typeof useJobDetailQuery>> = {},
) {
  vi.mocked(useJobDetailQuery).mockReturnValue({
    data: null,
    error: null,
    initialLoading: false,
    detailBusy: false,
    detailsLoading: false,
    detailFetchWarning: false,
    deferParam: "xalt,proc,multiprecision",
    loadFullDetail: vi.fn(),
    loadDetailWithoutDeferParts: vi.fn(),
    refetchDetail: vi.fn(),
    ...overrides,
  });
}

function setJobPlotsQueryMock(
  overrides: Partial<ReturnType<typeof useJobPlotsQuery>> = {},
) {
  vi.mocked(useJobPlotsQuery).mockReturnValue({
    plots: createEmptyJobPlotsState(false),
    plotsLoading: false,
    plotsFetchFailed: false,
    retryJobPlots: vi.fn(),
    ...overrides,
  });
}

function mockAllPlotCallsReady() {
  setJobPlotsQueryMock({
    plots: plotsStateFromBatchResponse(batchPlotsResponseWithRoots()),
    plotsLoading: false,
  });
}



function renderJobDetail(
  pk = "12345",
  session = { is_staff: false },
  search = "",
) {
  resetNextNavigationMock({
    pathname: `/machine/job/${pk}/`,
    params: { pk },
    searchParams: new URLSearchParams(search),
  });
  const query = search ? `?${search}` : "";
  return renderWithProviders(<JobDetail />, {
    session,
    initialPath: `/job/${pk}${query}`,
    withNavigationSync: true,
  });
}

/** Mounted analysis tabpanel named by its tab (aria-labelledby), hidden or not. */
function analysisPanel(tabName: string) {
  return screen.queryByRole("tabpanel", { name: tabName, hidden: true });
}

describe("JobDetail", () => {
  beforeEach(() => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    mockAllPlotCallsReady();
    vi.mocked(captureJobDetailPrintBokehSnapshots).mockClear();
    vi.mocked(disposeJobDetailPrintBokehTargets).mockClear();
  });

  afterEach(() => {
    printTestFlags.settleAllPrintPlots = false;
    vi.restoreAllMocks();
    vi.mocked(useJobDetailQuery).mockReset();
    vi.mocked(useJobPlotsQuery).mockReset();
    vi.mocked(captureJobDetailPrintBokehSnapshots).mockClear();
    vi.mocked(disposeJobDetailPrintBokehTargets).mockClear();
    delete window.Bokeh;
  });


  it("does not render unsafe javascript: client log links", async () => {
    setJobDetailQueryMock({ data: {
      ...minimalJobDetailResponse,
      client_url: "javascript:alert(1)",
      server_url: "https://logs.example/job/1",
    } });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("link", { name: "Server Logs" })).toBeInTheDocument();
    });
    expect(screen.queryByRole("link", { name: "Client Logs" })).not.toBeInTheDocument();
  });

  it("labels the fsio table column Shared File System", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(
        screen.getByRole("columnheader", { name: "Shared File System" }),
      ).toBeInTheDocument();
    });
  });

  it("has no serious axe violations when job detail is loaded", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    const view = renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getAllByRole("tabpanel").length).toBeGreaterThan(0);
    });
    // Covers aria-valid-attr-value: the selected tab's aria-controls must name its mounted panel.
    expect(await axeSeriousViolations(view.container)).toEqual([]);
    const selectedTab = screen.getByRole("tab", { selected: true });
    expect(document.getElementById(selectedTab.getAttribute("aria-controls") ?? "")).toBe(
      screen.getByRole("tabpanel"),
    );
  });

  it("renders a Print button after job detail loads", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
  });

  it("omits Job h1 and Full scheduling record; Print stays by breadcrumbs", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    expect(screen.queryByRole("heading", { name: "Job 12345" })).not.toBeInTheDocument();
    expect(screen.queryByText("Full scheduling record")).not.toBeInTheDocument();
    expect(screen.getByText("Job 12345")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
  });

  it("force-mounts and unhides in-scope plot panels during print prep even on Metrics tab", async () => {
    printTestFlags.settleAllPrintPlots = true;
    const loadDetailWithoutDeferParts = vi.fn();
    const tinyPng =
      "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";
    vi.mocked(captureJobDetailPrintBokehSnapshots).mockReturnValue({
      "job-mscript-12345": tinyPng,
      "job-roofline-12345": tinyPng,
      "job-gpu-roofline-12345": tinyPng,
      "job-multiprecision-cpu-12345": tinyPng,
      "job-multiprecision-gpu-12345": tinyPng,
    });
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        multiprecision_cpu_plot_item: VALID_BOKEH_JSON_ITEM,
        multiprecision_cpu_unavailable_reason: null,
        multiprecision_gpu_plot_item: VALID_BOKEH_JSON_ITEM,
        multiprecision_gpu_unavailable_reason: null,
      },
      loadDetailWithoutDeferParts,
    });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse(batchPlotsResponseWithRoots()),
      plotsLoading: false,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    expect(screen.queryByRole("heading", { name: "Summary plots", level: 3 })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));

    await waitFor(() => {
      expect(document.querySelector("[data-job-detail-print='1']")).toBeTruthy();
      expect(document.querySelector("[data-job-detail-print-plots='1']")).toBeTruthy();
      const summaryPanel = analysisPanel("Summary plots");
      const metricsPanel = analysisPanel("Metrics");
      const mpPanel = analysisPanel("Multiprecision Mix");
      expect(summaryPanel).toBeTruthy();
      expect(mpPanel).toBeTruthy();
      expect(summaryPanel?.hasAttribute("hidden")).toBe(false);
      expect(metricsPanel?.hasAttribute("hidden")).toBe(false);
      expect(mpPanel?.hasAttribute("hidden")).toBe(false);
    });
    expect(loadDetailWithoutDeferParts).toHaveBeenCalledWith(["xalt", "proc"]);
    expect(analysisPanel("Processes")).not.toBeInTheDocument();
    expect(analysisPanel("Device data")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(printSpy).toHaveBeenCalled();
    });
    expect(captureJobDetailPrintBokehSnapshots).toHaveBeenCalledWith("12345");
    expect(disposeJobDetailPrintBokehTargets).toHaveBeenCalledWith(
      "12345",
      expect.arrayContaining([
        "job-mscript-12345",
        "job-roofline-12345",
        "job-gpu-roofline-12345",
        "job-multiprecision-cpu-12345",
        "job-multiprecision-gpu-12345",
      ]),
    );
    expect(document.querySelectorAll("img.job-detail-print-plot-snapshot").length).toBeGreaterThan(
      0,
    );
    expect(screen.getByRole("heading", { name: "Summary plots", level: 3 })).toBeInTheDocument();
    printSpy.mockRestore();
  });

  it("keeps live plot embeds when capture returns no snapshots", async () => {
    printTestFlags.settleAllPrintPlots = true;
    vi.mocked(captureJobDetailPrintBokehSnapshots).mockReturnValue({});
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        multiprecision_cpu_plot_item: VALID_BOKEH_JSON_ITEM,
        multiprecision_cpu_unavailable_reason: null,
        multiprecision_gpu_plot_item: VALID_BOKEH_JSON_ITEM,
        multiprecision_gpu_unavailable_reason: null,
      },
    });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse(batchPlotsResponseWithRoots()),
      plotsLoading: false,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(printSpy).toHaveBeenCalled();
    });
    expect(disposeJobDetailPrintBokehTargets).toHaveBeenCalledWith("12345", []);
    expect(document.querySelectorAll("img.job-detail-print-plot-snapshot").length).toBe(0);
    expect(screen.getByRole("heading", { name: "Summary plots", level: 3 })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "CPU Roofline", level: 3 })).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "CPU Multiprecision Mix", level: 3 }),
    ).toBeInTheDocument();
    expect(document.querySelector("#job-mscript-12345")).toBeTruthy();
    printSpy.mockRestore();
  });

  it("hides unavailable plot blocks under print layout", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse({
        ...minimalBatchPlotsResponse,
        mplot_unavailable_reason: "Missing summary",
        rplot_unavailable_reason: "Missing CPU roofline",
        grplot_unavailable_reason: "Missing GPU roofline",
      }),
      plotsLoading: false,
    });
    vi.mocked(captureJobDetailPrintBokehSnapshots).mockReturnValue({});
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(document.querySelector("[data-job-detail-print='1']")).toBeTruthy();
      expect(printSpy).toHaveBeenCalled();
    });
    expect(screen.queryByRole("heading", { name: "Summary plots", level: 3 })).not.toBeInTheDocument();
    expect(screen.queryByText(/Unavailable/i)).not.toBeInTheDocument();
    printSpy.mockRestore();
  });

  it("does not call window.print while rank-0 plots payload is still null", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    setJobPlotsQueryMock({
      plots: null,
      plotsLoading: false,
      plotsFetchFailed: false,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(document.querySelector("[data-job-detail-print='1']")).toBeTruthy();
      expect(document.querySelector("[data-job-detail-print-preparing='1']")).toBeTruthy();
    });
    expect(printSpy).not.toHaveBeenCalled();
    printSpy.mockRestore();
  });

  it("keeps Metrics tables after afterprint when detailsLoading and allows second Print", async () => {
    const detailWithMetrics = {
      ...minimalJobDetailResponse,
      metrics_list: [
        {
          metric: "avg_freq",
          type: "pmc",
          units: "GHz",
          value: 2.5,
          no_data_reason: null,
        },
      ],
    };
    setJobDetailQueryMock({ data: detailWithMetrics });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse({
        ...minimalBatchPlotsResponse,
        mplot_unavailable_reason: "Missing summary",
        rplot_unavailable_reason: "Missing CPU roofline",
        grplot_unavailable_reason: "Missing GPU roofline",
      }),
      plotsLoading: false,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    const view = renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(printSpy).toHaveBeenCalledTimes(1);
    });
    fireEvent(window, new Event("afterprint"));
    await waitFor(() => {
      expect(document.querySelector("[data-job-detail-print='1']")).toBeNull();
    });

    setJobDetailQueryMock({
      data: detailWithMetrics,
      detailsLoading: true,
      detailBusy: true,
      deferParam: "xalt,proc",
    });
    view.rerender(<JobDetail />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });
    expect(screen.queryByText("Loading job-level metrics…")).not.toBeInTheDocument();
    expect(screen.getByText(/Updating job-level metrics/i)).toBeInTheDocument();
    expect(document.querySelector(".job-detail-metrics-section")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(printSpy).toHaveBeenCalledTimes(2);
    });
    expect(analysisPanel("Metrics")).toBeTruthy();
    expect(document.querySelector(".job-detail-metrics-section")).toBeTruthy();
    printSpy.mockRestore();
  });

  it("rank 1 print is metrics-only (no plot panels, no plot defer clear)", async () => {
    const loadDetailWithoutDeferParts = vi.fn();
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Metrics available",
            tone: "info",
            sort_rank: 1,
            aria_label: "Metrics available",
          },
        },
      },
      loadDetailWithoutDeferParts,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(document.querySelector("[data-job-detail-print='1']")).toBeTruthy();
      expect(document.querySelector("[data-job-detail-print-plots='0']")).toBeTruthy();
      expect(printSpy).toHaveBeenCalled();
    });
    expect(analysisPanel("Summary plots")).not.toBeInTheDocument();
    expect(analysisPanel("Multiprecision Mix")).not.toBeInTheDocument();
    expect(loadDetailWithoutDeferParts).not.toHaveBeenCalledWith(["xalt", "proc"]);
    printSpy.mockRestore();
  });

  it("ranks 2–6 Print shows no-data dialog and does not call window.print", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Too few samples to complete",
            tone: "muted",
            sort_rank: 2,
            aria_label: "Too few samples",
          },
        },
      },
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(screen.getByRole("dialog")).toBeInTheDocument();
      expect(screen.getByText(/there is no data to print/i)).toBeInTheDocument();
    });
    expect(printSpy).not.toHaveBeenCalled();
    expect(document.querySelector("[data-job-detail-print='1']")).toBeNull();
    printSpy.mockRestore();
  });

  it("rank 6 Print shows no-data dialog (not metrics-only print)", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Metrics & Plots not yet completed",
            tone: "warning",
            sort_rank: 6,
            aria_label: "not yet completed",
          },
        },
      },
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(screen.getByText(/there is no data to print/i)).toBeInTheDocument();
    });
    expect(printSpy).not.toHaveBeenCalled();
    printSpy.mockRestore();
  });

  it("calls window.print after readiness and restores layout on afterprint", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse({
        ...minimalBatchPlotsResponse,
        mplot_unavailable_reason: "Missing summary",
        rplot_unavailable_reason: "Missing CPU roofline",
        grplot_unavailable_reason: "Missing GPU roofline",
      }),
      plotsLoading: false,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^print$/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));

    await waitFor(() => {
      expect(printSpy).toHaveBeenCalledTimes(1);
    });
    expect(document.querySelector("[data-job-detail-print='1']")).toBeTruthy();

    fireEvent(window, new Event("afterprint"));

    await waitFor(() => {
      expect(document.querySelector("[data-job-detail-print='1']")).toBeNull();
    });
    expect(screen.queryByText("Preparing print…")).not.toBeInTheDocument();
    printSpy.mockRestore();
  });

  it("shows Sample Count for staff when API includes staff_metrics_distinct_time_count", async () => {
    setJobDetailQueryMock({ data: {
      ...minimalJobDetailResponse,
      staff_metrics_distinct_time_count: 1250,
    } });

    renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.getByText("Sample Count")).toBeInTheDocument();
    expect(screen.getByText("1,250.00")).toBeInTheDocument();
  });

  it("shows Artifact schema for staff when API includes staff_artifact_contract", async () => {
    setJobDetailQueryMock({ data: {
      ...minimalJobDetailResponse,
      staff_metrics_distinct_time_count: 1250,
      staff_artifact_contract: {
        current_plot: 11,
        current_detail: 8,
        db_plot: [10, 11],
        db_detail: [],
      },
    } });

    renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.getByText("Artifact schema")).toBeInTheDocument();
    expect(screen.getByText("Runtime schema: plot 11, detail 8")).toBeInTheDocument();
    expect(
      screen.getByText("Stored schema column: plot 10–11, detail none"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/does not mean plots are missing/i),
    ).not.toBeInTheDocument();
  });

  it("does not show Sample Count table for non-staff", async () => {
    setJobDetailQueryMock({ data: {
      ...minimalJobDetailResponse,
      staff_metrics_distinct_time_count: 999,
      staff_artifact_contract: {
        current_plot: 11,
        current_detail: 8,
        db_plot: [11],
        db_detail: [8],
      },
    } });

    renderJobDetail("12345", { is_staff: false });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.queryByText("Sample Count")).not.toBeInTheDocument();
    expect(screen.queryByText("Artifact schema")).not.toBeInTheDocument();
  });

  it("shows loading indicator while job detail is fetching", () => {
    setJobDetailQueryMock({ initialLoading: true, data: null });

    renderJobDetail();
    expect(
      screen.getByRole("status", { name: /loading job detail/i })
    ).toBeInTheDocument();
  });

  it("loads job detail page without plots on default metrics tab", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse, initialLoading: false });
    setJobPlotsQueryMock({
      plots: createEmptyJobPlotsState(true),
      plotsLoading: true,
    });

    renderJobDetail("12345");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.getAllByText("testjob").length).toBeGreaterThanOrEqual(1);
    expect(useJobPlotsQuery).toHaveBeenCalledWith("12345", false);
    expect(screen.queryByText("Loading job plots…")).not.toBeInTheDocument();
    expect(screen.queryByText("No plots available for this job")).not.toBeInTheDocument();
    expect(screen.queryByText("Plots not yet completed.")).not.toBeInTheDocument();
  });

  it("disables plot query when job detail fails", async () => {
    setJobDetailQueryMock({ data: null, error: "Job not found", initialLoading: false });

    renderJobDetail();

    await waitFor(() => {
      expect(screen.getByText(/Error: Job not found/)).toBeInTheDocument();
    });

    expect(useJobPlotsQuery).toHaveBeenCalledWith("12345", false);
  });

  it("does not use invalid legacy column class for log link container", async () => {
    setJobDetailQueryMock({ data: 
      minimalJobDetailResponse
     });

    const { container } = renderJobDetail("12345");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });

    expect(container.querySelector(".col-sm-20")).toBeNull();
    expect(container.querySelector("#job-detail-resources")).toBeTruthy();
  });

  it("uses one metrics table when only one job-level metric exists", async () => {
    const oneMetric = {
      ...minimalJobDetailResponse,
      metrics_list: [
        {
          metric: "avg_freq",
          type: "pmc",
          units: "GHz",
          value: 2.5,
          no_data_reason: null,
        },
      ],
    };
    setJobDetailQueryMock({ data: oneMetric });

    const { container } = renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Network", level: 3 })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "GPU", level: 3 })).not.toBeInTheDocument();
    expect(container.querySelector(".job-detail-metrics-two-col")).toBeNull();
    expect(container.querySelectorAll(".job-detail-metrics-table")).toHaveLength(1);
  });

  it("shows the shared-node help footer on Metrics tab rows when is_shared_node is true", async () => {
    const sharedNodeDetail = {
      ...minimalJobDetailResponse,
      metrics_list: [
        {
          metric: "avg_freq",
          type: "pmc",
          units: "GHz",
          value: 2.5,
          no_data_reason: null,
        },
      ],
      is_shared_node: true,
    };
    setJobDetailQueryMock({ data: sharedNodeDetail });

    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /help: avg_freq/i }));
    expect(
      screen.getByTestId("variable-info-shared-node-footer"),
    ).toHaveTextContent(/shared node/i);
  });

  it("omits the shared-node help footer on Metrics tab rows when is_shared_node is false", async () => {
    const exclusiveDetail = {
      ...minimalJobDetailResponse,
      metrics_list: [
        {
          metric: "avg_freq",
          type: "pmc",
          units: "GHz",
          value: 2.5,
          no_data_reason: null,
        },
      ],
      is_shared_node: false,
    };
    setJobDetailQueryMock({ data: exclusiveDetail });

    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /help: avg_freq/i }));
    expect(screen.queryByTestId("variable-info-shared-node-footer")).not.toBeInTheDocument();
  });

  it("shows the shared-node help footer in the Summary plot metric-help strip when is_shared_node is true", async () => {
    setJobDetailQueryMock({
      data: { ...minimalJobDetailResponse, is_shared_node: true },
    });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");
    fireEvent.click(
      await screen.findByRole("button", { name: /^help: node_power_est_w$/i }),
    );
    expect(
      screen.getByTestId("variable-info-shared-node-footer"),
    ).toHaveTextContent(/shared node/i);
  });

  it("omits the shared-node help footer for job-scoped CPU in the Summary plot metric-help strip", async () => {
    setJobDetailQueryMock({
      data: { ...minimalJobDetailResponse, is_shared_node: true },
    });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");
    fireEvent.click(await screen.findByRole("button", { name: /^help: cpu$/i }));
    expect(screen.queryByTestId("variable-info-shared-node-footer")).not.toBeInTheDocument();
  });

  it("splits job-level metrics row-major into two tables for wide layout when more than one metric", async () => {
    const fourMetrics = {
      ...minimalJobDetailResponse,
      metrics_list: [
        {
          metric: "avg_freq",
          type: "pmc",
          units: "GHz",
          value: 2.5,
          no_data_reason: null,
        },
        {
          metric: "avg_mbw",
          type: "pmc",
          units: "GB/s",
          value: 100,
          no_data_reason: null,
        },
        {
          metric: "avg_cpuusage",
          type: "pmc",
          units: "cores",
          value: 64,
          no_data_reason: null,
        },
        {
          metric: "avg_flops64b",
          type: "pmc",
          units: "GFLOP/s",
          value: 12,
          no_data_reason: null,
        },
      ],
    };
    setJobDetailQueryMock({ data: fourMetrics });

    const { container } = renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });

    const tables = container.querySelectorAll(
      ".job-detail-metrics-two-col .job-detail-metrics-table",
    );
    expect(tables).toHaveLength(2);

    const leftLabels = Array.from(tables[0]?.querySelectorAll("tbody tr") ?? []).map(
      (row) => row.textContent ?? "",
    );
    const rightLabels = Array.from(tables[1]?.querySelectorAll("tbody tr") ?? []).map(
      (row) => row.textContent ?? "",
    );

    expect(leftLabels).toEqual(
      expect.arrayContaining([
        expect.stringContaining("Average effective CPU frequency"),
        expect.stringContaining("Average CPU cores in use"),
      ]),
    );
    expect(rightLabels).toEqual(
      expect.arrayContaining([
        expect.stringContaining("Average DRAM memory bandwidth"),
        expect.stringContaining("Average double-precision FLOP rate"),
      ]),
    );
    expect(leftLabels[0]).toContain("Average effective CPU frequency");
    expect(rightLabels[0]).toContain("Average DRAM memory bandwidth");
    expect(leftLabels[1]).toContain("Average CPU cores in use");
    expect(rightLabels[1]).toContain("Average double-precision FLOP rate");
  });

  it("groups Metrics tab into source subsections with Memory/NUMA under CPU", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: 2.5,
            no_data_reason: null,
          },
          {
            metric: "mem_hwm",
            type: "host_mem",
            units: "GB",
            value: 64,
            no_data_reason: null,
          },
          {
            metric: "max_numa_remote_rate",
            type: "host_numa",
            units: null,
            value: 0.1,
            no_data_reason: null,
          },
          {
            metric: "detail_gpu_count",
            type: "gpu",
            units: null,
            value: 4,
            no_data_reason: null,
          },
          {
            metric: "avg_sharedfs_bw",
            type: "lustre_llite",
            units: "MB/s",
            value: 100,
            no_data_reason: null,
          },
          {
            metric: "avg_ibbw",
            type: "host_ib",
            units: "GB/s",
            value: 50,
            no_data_reason: null,
          },
          {
            metric: "job_cpu_gpu_watt_hours",
            type: "job",
            units: "Wh",
            value: 10,
            no_data_reason: null,
          },
        ],
      },
    });

    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });

    const sectionHeadings = screen
      .getAllByRole("heading", { level: 3 })
      .map((el) => el.textContent)
      .filter((t) =>
        ["CPU", "GPU", "File System", "Network", "Misc"].includes(t ?? ""),
      );
    expect(sectionHeadings).toEqual([
      "CPU",
      "GPU",
      "File System",
      "Network",
      "Misc",
    ]);

    const cpuSection = screen.getByRole("heading", { name: "CPU", level: 3 }).parentElement;
    expect(cpuSection?.textContent).toMatch(/Peak process resident memory/);
    expect(cpuSection?.textContent).toMatch(/Peak non-local NUMA memory access rate/);
  });

  it("wraps Metrics source subsections in Cards", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: 2.5,
            no_data_reason: null,
          },
        ],
      },
    });
    const { container } = renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });
    const cpuCard = container.querySelector('[data-metrics-section="cpu"]');
    const networkCard = container.querySelector('[data-metrics-section="network"]');
    expect(cpuCard?.getAttribute("data-slot")).toBe("card");
    expect(networkCard?.getAttribute("data-slot")).toBe("card");
    expect(cpuCard?.textContent).toMatch(/Average effective CPU frequency/);
  });

  it("hides empty GPU section and always shows Network with empty body", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: 2.5,
            no_data_reason: null,
          },
        ],
      },
    });

    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });
    expect(screen.queryByRole("heading", { name: "GPU", level: 3 })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "File System", level: 3 })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Misc", level: 3 })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Network", level: 3 })).toBeInTheDocument();
    const networkSection = screen.getByRole("heading", { name: "Network", level: 3 })
      .parentElement;
    expect(networkSection?.textContent).toMatch(/Data not available/);
  });

  it("shows no_data_reason text for staff when a metric has no numeric value", async () => {
    const detailWithMetricMessage = {
      ...minimalJobDetailResponse,
      metrics_list: [
        {
          metric: "avg_freq",
          type: "pmc",
          units: "GHz",
          value: null,
          no_data_reason: "No usable PMC telemetry for average CPU frequency",
        },
      ],
    };
    setJobDetailQueryMock({ data: detailWithMetricMessage });

    renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByText(/Metrics not computed \(1\.00\)/)).toBeInTheDocument();
    });
    expect(
      screen.queryByText("No usable PMC telemetry for average CPU frequency"),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByText(/Metrics not computed \(1\.00\)/));
    await waitFor(() => {
      expect(
        screen.getByText("No usable PMC telemetry for average CPU frequency"),
      ).toBeInTheDocument();
    });
  });

  it("wraps long metrics value cells so tables do not force horizontal scroll", async () => {
    const longReason =
      "No usable PMC telemetry for average CPU frequency across all sampled hosts during the job window";
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: null,
            no_data_reason: longReason,
          },
        ],
      },
    });

    const { container } = renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByText(/Metrics not computed \(1\.00\)/)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText(/Metrics not computed \(1\.00\)/));
    await waitFor(() => {
      expect(screen.getByText(longReason)).toBeInTheDocument();
    });

    const metricsTable = container.querySelector(
      ".job-detail-metrics-not-computed .job-detail-metrics-table",
    );
    expect(metricsTable).not.toBeNull();
    const valueCell = screen.getByText(longReason).closest("td");
    expect(valueCell).not.toBeNull();
    expect(metricsTable?.contains(valueCell)).toBe(true);
    expect(valueCell?.className).toMatch(/whitespace-normal/);
    expect(valueCell?.className).toMatch(/break-words/);
    expect(valueCell?.className).toMatch(/overflow-wrap:anywhere|\[overflow-wrap:anywhere\]/);
  });

  it("shows generic no-data text for non-staff when the API withholds the reason", async () => {
    // The API sends researchers a null reason for causes they should not see.
    const detailWithMetricMessage = {
      ...minimalJobDetailResponse,
      metrics_list: [
        {
          metric: "avg_freq",
          type: "pmc",
          units: "GHz",
          value: null,
          no_data_reason: null,
        },
      ],
    };
    setJobDetailQueryMock({ data: detailWithMetricMessage });

    renderJobDetail("12345", { is_staff: false });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByText(/Metrics not computed \(1\.00\)/)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText(/Metrics not computed \(1\.00\)/));
    await waitFor(() => {
      expect(screen.getAllByText("Data not available.").length).toBeGreaterThan(0);
    });
  });

  it("shows a researcher-visible sentinel reason (counter not present) to non-staff", async () => {
    const reason = "host_ib: counter not present (2/2 hosts)";
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_ibbw",
            type: "host_ib",
            units: "MB/s",
            value: null,
            no_data_reason: reason,
          },
        ],
      },
    });

    renderJobDetail("12345", { is_staff: false });

    await waitFor(() => {
      expect(screen.getByText(/Metrics not computed \(1\.00\)/)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText(/Metrics not computed \(1\.00\)/));
    await waitFor(() => {
      expect(screen.getByText(reason)).toBeInTheDocument();
    });
  });

  it("shows the decoded sentinel cause and the quality note to staff", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_ibbw",
            type: "host_ib",
            units: "MB/s",
            value: 12.5,
            no_data_reason: "estimated: 3/64 devices unreadable (read failed), scaled",
          },
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: null,
            no_data_reason: "host_cpu_hw: not updated this cycle (1/1 hosts)",
          },
        ],
      },
    });

    renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(
        screen.getByText("12.50 (estimated: 3/64 devices unreadable (read failed), scaled)"),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText(/Metrics not computed \(1\.00\)/));
    await waitFor(() => {
      expect(
        screen.getByText("host_cpu_hw: not updated this cycle (1/1 hosts)"),
      ).toBeInTheDocument();
    });
  });

  it("keeps valued metrics visible and collapses non-value rows under Metrics not computed", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: 2.5,
            no_data_reason: null,
          },
          {
            metric: "avg_cpuusage",
            type: "host_cpu",
            units: "#cores",
            value: 32,
            no_data_reason: null,
          },
          {
            metric: "avg_flops64b",
            type: "pmc",
            units: "GFLOPS",
            value: null,
            no_data_reason: "No usable PMC telemetry for average FLOPS",
          },
        ],
      },
    });

    renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });
    const cpuCard = document.querySelector('[data-metrics-section="cpu"]');
    expect(cpuCard?.textContent).toMatch(/Average effective CPU frequency/);
    expect(cpuCard?.textContent).toMatch(/Average CPU cores in use/);
    expect(screen.getByText(/Metrics not computed \(1\.00\)/)).toBeInTheDocument();
    expect(
      screen.queryByText("No usable PMC telemetry for average FLOPS"),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByText(/Metrics not computed \(1\.00\)/));
    await waitFor(() => {
      expect(
        screen.getByText("No usable PMC telemetry for average FLOPS"),
      ).toBeInTheDocument();
    });
  });

  it("shows only Metrics not computed when a section has no valued rows", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: null,
            no_data_reason: "Metric not computed",
          },
          {
            metric: "avg_flops64b",
            type: "pmc",
            units: "GFLOPS",
            value: null,
            no_data_reason: "No usable PMC telemetry for average FLOPS",
          },
        ],
      },
    });

    renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CPU", level: 3 })).toBeInTheDocument();
    });
    const cpuCard = document.querySelector('[data-metrics-section="cpu"]');
    expect(cpuCard?.querySelector(".job-detail-metrics-not-computed")).toBeTruthy();
    expect(screen.getByText(/Metrics not computed \(2\.00\)/)).toBeInTheDocument();
    // No redundant empty-state paragraph above the collapsible.
    const emptyParas = Array.from(cpuCard?.querySelectorAll("p.text-muted-foreground") ?? []);
    expect(emptyParas.filter((p) => p.textContent === "Data not available.")).toHaveLength(0);
  });

  it("makes the whole Metrics not computed header row the click target", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          { metric: "avg_freq", type: "pmc", units: "GHz", value: null },
        ],
      },
    });

    renderJobDetail("12345", { is_staff: true });

    const trigger = await screen.findByRole("button", {
      name: /Metrics not computed \(1\.00\)/,
    });
    // Padding lives on the full-width trigger, not the bordered box, so no
    // part of the header row is a dead zone.
    expect(trigger.className).toMatch(/\bw-full\b/);
    expect(trigger.className).toMatch(/\bpx-3\b/);
    const box = trigger.closest(".job-detail-metrics-not-computed");
    expect(box?.className).not.toMatch(/\bp[xy]-\d/);
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
  });

  it("opens Metrics not computed sections during print prep", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_freq",
            type: "pmc",
            units: "GHz",
            value: 2.5,
            no_data_reason: null,
          },
          {
            metric: "avg_flops64b",
            type: "pmc",
            units: "GFLOPS",
            value: null,
            no_data_reason: "No usable PMC telemetry for average FLOPS",
          },
        ],
      },
    });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse({
        ...minimalBatchPlotsResponse,
        mplot_unavailable_reason: "Missing summary",
        rplot_unavailable_reason: "Missing CPU roofline",
        grplot_unavailable_reason: "Missing GPU roofline",
      }),
      plotsLoading: false,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
    renderJobDetail("12345", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByText(/Metrics not computed \(1\.00\)/)).toBeInTheDocument();
    });
    expect(
      screen.queryByText("No usable PMC telemetry for average FLOPS"),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^print$/i }));
    await waitFor(() => {
      expect(
        screen.getByText("No usable PMC telemetry for average FLOPS"),
      ).toBeInTheDocument();
    });
    printSpy.mockRestore();
  });

  it("keeps host-level loading message visible while plots are loading on Summary", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    setJobPlotsQueryMock({
      plots: createEmptyJobPlotsState(true),
      plotsLoading: true,
    });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.getByText("Loading job plots…")).toBeInTheDocument();
  });

  it("hides plot loading message when batch plots are ready on Summary", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse(batchPlotsResponseWithRoots()),
      plotsLoading: false,
    });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.queryByText("Loading job plots…")).not.toBeInTheDocument();
  });

  it("disables plot query at rank 1 and shows Plots not yet completed on Summary", async () => {
    const loadDetailWithoutDeferParts = vi.fn();
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Metrics available",
            tone: "warning",
            aria_label: "Metrics available",
            sort_rank: 1,
          },
        },
      },
      loadDetailWithoutDeferParts,
    });
    setJobPlotsQueryMock({ plotsLoading: false });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");

    await waitFor(() => {
      expect(screen.getByText("Plots not yet completed.")).toBeInTheDocument();
    });
    expect(useJobPlotsQuery).toHaveBeenCalledWith("12345", false);
    expect(screen.queryByText("Loading job plots…")).not.toBeInTheDocument();
  });

  it("shows No plots available for this job on Summary at rank 2", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Too few samples to complete",
            tone: "muted",
            aria_label: "Too few samples to complete",
            sort_rank: 2,
          },
        },
      },
    });
    setJobPlotsQueryMock({ plotsLoading: false });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");

    await waitFor(() => {
      expect(screen.getByText("No plots available for this job")).toBeInTheDocument();
    });
    expect(useJobPlotsQuery).toHaveBeenCalledWith("12345", false);
  });

  it("shows Plots not yet completed on Multiprecision Mix at rank 6 and keeps multiprecision deferred", async () => {
    const loadDetailWithoutDeferParts = vi.fn();
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Metrics & Plots not yet completed",
            tone: "muted",
            aria_label: "Metrics & Plots not yet completed",
            sort_rank: 6,
          },
        },
      },
      loadDetailWithoutDeferParts,
    });

    renderJobDetail("12345", { is_staff: false }, "tab=multiprecisionMix");

    await waitFor(() => {
      expect(screen.getByText("Plots not yet completed.")).toBeInTheDocument();
    });
    expect(loadDetailWithoutDeferParts).toHaveBeenCalledWith([
      "xalt",
      "proc",
      "multiprecision",
    ]);
    expect(screen.queryByRole("heading", { name: "CPU Multiprecision Mix" })).not.toBeInTheDocument();
  });

  it("shows No plots available for this job on Multiprecision Mix at rank 2", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Too few samples to complete",
            tone: "muted",
            aria_label: "Too few samples to complete",
            sort_rank: 2,
          },
        },
      },
    });

    renderJobDetail("12345", { is_staff: false }, "tab=multiprecisionMix");

    await waitFor(() => {
      expect(screen.getByText("No plots available for this job")).toBeInTheDocument();
    });
    expect(screen.queryByRole("heading", { name: "CPU Multiprecision Mix" })).not.toBeInTheDocument();
  });

  it("enables plot query at rank 0 on Summary", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    mockAllPlotCallsReady();

    renderJobDetail("12345", { is_staff: false }, "tab=summary");

    await waitFor(() => {
      expect(useJobPlotsQuery).toHaveBeenCalledWith("12345", true);
    });
  });

  it("shows Plots not yet completed on Roofline at rank 1", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Metrics available",
            tone: "warning",
            aria_label: "Metrics available",
            sort_rank: 1,
          },
        },
      },
    });

    renderJobDetail("12345", { is_staff: false }, "tab=roofline");

    await waitFor(() => {
      expect(screen.getByText("Plots not yet completed.")).toBeInTheDocument();
    });
    expect(useJobPlotsQuery).toHaveBeenCalledWith("12345", false);
  });

  it("centers standalone tab status messages with bottom padding", async () => {
    const tabStatus = (text: string) =>
      screen.getByText(text, { selector: "p.tab-status-message" });

    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          performance: {
            label: "Metrics available",
            tone: "warning",
            aria_label: "Metrics available",
            sort_rank: 1,
          },
        },
      },
    });
    setJobPlotsQueryMock({ plotsLoading: false });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");

    await waitFor(() => {
      expect(tabStatus("Plots not yet completed.")).toBeInTheDocument();
    });
    const gate = tabStatus("Plots not yet completed.");
    expect(gate).toHaveAttribute("role", "status");
    expect(gate).toHaveClass("tab-status-message", "text-center", "pb-16");

    fireEvent.click(screen.getByRole("tab", { name: "Metrics" }));
    await waitFor(() => {
      expect(tabStatus("Data not available.")).toBeInTheDocument();
    });
    expect(tabStatus("Data not available.")).toHaveClass(
      "tab-status-message",
      "text-center",
      "pb-16",
    );

    fireEvent.click(screen.getByRole("tab", { name: "Processes" }));
    await waitFor(() => {
      expect(tabStatus("Data not available.")).toBeInTheDocument();
    });
    expect(tabStatus("Data not available.")).toHaveClass(
      "tab-status-message",
      "text-center",
      "pb-16",
    );

    fireEvent.click(screen.getByRole("tab", { name: "Device data" }));
    await waitFor(() => {
      expect(tabStatus("Data not available.")).toBeInTheDocument();
    });
    const deviceEmpty = tabStatus("Data not available.");
    expect(deviceEmpty).toHaveAttribute("role", "status");
    expect(deviceEmpty).toHaveClass("tab-status-message", "text-center", "pb-16");
    expect(document.querySelector(".text-md-start")).toBeNull();
  });

  it("shows GPU count from monitor when utilization stats are absent", async () => {
    const detailGpuCountOnly = {
      ...minimalJobDetailResponse,
      gpu_active: null,
      gpu_utilization_max: null,
      gpu_utilization_mean: null,
      gpu_count: 4,
    };
    setJobDetailQueryMock({ data: 
      detailGpuCountOnly
     });

    renderJobDetail("12345");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.getByText("Total GPUs allocated:")).toBeInTheDocument();
    expect(screen.getByText("4.00")).toBeInTheDocument();
  });

  it("orders Resources Cards Watt hours → GPU Information → Shared File Systems → logs", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        gpu_count: 4,
        gpu_active: 2,
        client_url: "https://logs.example/client/1",
        server_url: "https://logs.example/server/1",
        metrics_list: [
          {
            metric: "job_cpu_gpu_watt_hours",
            type: "job",
            units: "Wh",
            value: 12.5,
            no_data_reason: null,
          },
        ],
      },
    });
    const { container } = renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "GPU Information", level: 3 })).toBeInTheDocument();
    });
    const blocks = Array.from(
      container.querySelectorAll("[data-resources-block]"),
    ).map((el) => el.getAttribute("data-resources-block"));
    expect(blocks).toEqual(["watt-hours", "gpu", "shared-fs", "logs"]);
    expect(container.querySelectorAll('#job-detail-resources [data-slot="card"]').length).toBe(4);
  });

  it("shows GPU inventory collapsed under aggregates until expanded", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        gpu_active: 2,
        gpu_utilization_max: 160.0,
        gpu_utilization_mean: 80.0,
        gpu_count: 4,
        gpu_inventory: [
          {
            host: "c561-007",
            dev: "0",
            type: "nvidia_gpu",
            util_max: 90.0,
            util_mean: 40.0,
            power_max_w: 250.0,
          },
          {
            host: "c561-007",
            dev: "1",
            type: "nvidia_gpu",
            util_max: 70.0,
            util_mean: 40.0,
            power_max_w: 200.0,
          },
        ],
      },
    });

    renderJobDetail("12345");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "GPU Information", level: 3 })).toBeInTheDocument();
    });
    expect(screen.getByText("Total GPUs allocated:")).toBeInTheDocument();
    expect(screen.getAllByText(/out of 400\.00/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/GPU inventory \(2\.00 devices\)/)).toBeInTheDocument();
    expect(screen.queryByRole("columnheader", { name: "Host" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByText(/GPU inventory \(2\.00 devices\)/));
    await waitFor(() => {
      expect(screen.getByRole("columnheader", { name: "Host" })).toBeInTheDocument();
    });
    expect(screen.getAllByText("c561-007").length).toBeGreaterThanOrEqual(1);
  });

  it("shows node-aggregate note and em dash Dev for empty-dev inventory when expanded", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        gpu_active: 1,
        gpu_utilization_max: 90.0,
        gpu_utilization_mean: 40.0,
        gpu_count: 16,
        gpu_inventory: [
          {
            host: "c561-007",
            dev: "",
            type: "nvidia_gpu",
            util_max: 90.0,
            util_mean: 40.0,
            power_max_w: 250.0,
          },
        ],
      },
    });

    renderJobDetail("12345");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "GPU Information", level: 3 })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByText(/GPU inventory \(1\.00 device\)/));
    await waitFor(() => {
      expect(screen.getByText(/Node-aggregate GPU telemetry/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/One row per host device/i)).not.toBeInTheDocument();
    const table = screen.getByRole("columnheader", { name: "Host" }).closest("table");
    expect(table?.textContent).toMatch(/—/);
  });

  it("renders one Bokeh embed when a host-level plot tab is selected", async () => {
    window.Bokeh = {
      embed: {
        embed_item: vi.fn(() => Promise.resolve()),
      },
    };
    setJobDetailQueryMock({ data: 
      minimalJobDetailResponse
     });

    renderJobDetail("12345", { is_staff: false }, "tab=summary");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(document.querySelectorAll(".bokeh-embed-wrapper").length).toBe(1);
    });
  });

  it("shows tab order with Summary second and Roofline third", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });

    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    const tabLabels = screen.getAllByRole("tab").map((tab) => tab.textContent);
    expect(tabLabels).toEqual([
      "Metrics",
      "Summary plots",
      "Roofline",
      "Multiprecision Mix",
      "Processes",
      "Execution and hosts",
      "Device data",
    ]);
  });

  it("renders both roofline embeds in the shared Roofline tab", async () => {
    window.Bokeh = {
      embed: {
        embed_item: vi.fn(() => Promise.resolve()),
      },
    };
    setJobDetailQueryMock({ data: 
      minimalJobDetailResponse
     });

    renderJobDetail("12345", { is_staff: false }, "tab=roofline");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    expect(
      screen.queryByText(/CPU and GPU roofline charts for this job/i),
    ).not.toBeInTheDocument();
    await waitFor(() => {
      expect(document.querySelectorAll(".bokeh-embed-wrapper").length).toBe(2);
    });
  });

  it("orders ready GPU roofline before unavailable CPU on the Roofline tab", async () => {
    window.Bokeh = {
      embed: {
        embed_item: vi.fn(() => Promise.resolve()),
      },
    };
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    setJobPlotsQueryMock({
      plots: plotsStateFromBatchResponse({
        ...minimalBatchPlotsResponse,
        rplot_item: null,
        rplot_unavailable_reason: "Missing CPU roofline",
        grplot_item: VALID_BOKEH_JSON_ITEM,
        grplot_unavailable_reason: null,
      }),
      plotsLoading: false,
    });

    renderJobDetail("12345", { is_staff: false }, "tab=roofline");
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: "GPU Roofline", level: 3 }),
      ).toBeInTheDocument();
    });
    const gpuHeading = screen.getByRole("heading", {
      name: "GPU Roofline",
      level: 3,
    });
    const cpuHeading = screen.getByRole("heading", {
      name: "CPU Roofline",
      level: 3,
    });
    expect(
      gpuHeading.compareDocumentPosition(cpuHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("orders ready GPU multiprecision before unavailable CPU", async () => {
    window.Bokeh = {
      embed: {
        embed_item: vi.fn(() => Promise.resolve()),
      },
    };
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        multiprecision_cpu_plot_item: null,
        multiprecision_cpu_unavailable_reason: "Missing CPU busy-ops mix",
        multiprecision_gpu_plot_item: VALID_BOKEH_JSON_ITEM,
        multiprecision_gpu_unavailable_reason: null,
      },
    });

    renderJobDetail("12345", { is_staff: false }, "tab=multiprecisionMix");
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: "GPU Multiprecision Mix", level: 3 }),
      ).toBeInTheDocument();
    });
    const gpuHeading = screen.getByRole("heading", {
      name: "GPU Multiprecision Mix",
      level: 3,
    });
    const cpuHeading = screen.getByRole("heading", {
      name: "CPU Multiprecision Mix",
      level: 3,
    });
    expect(
      gpuHeading.compareDocumentPosition(cpuHeading) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("shows per-plot loading copy while Bokeh embed is pending on a plot tab", async () => {
    window.Bokeh = {
      embed: {
        embed_item: vi.fn(() => new Promise(() => {})),
      },
    };
    setJobDetailQueryMock({ data: 
      minimalJobDetailResponse
     });
    mockAllPlotCallsReady();

    renderJobDetail("12345", { is_staff: false }, "tab=summary");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByText(/Loading Summary plots/i)).toBeInTheDocument();
    });
  });

  it("shows multiprecision unavailable copy while full job detail fetch is still pending", async () => {
    setJobDetailQueryMock({
      data: minimalJobDetailResponse,
      detailsLoading: true,
    });
    renderJobDetail("12345", { is_staff: false }, "tab=multiprecisionMix");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getAllByText("Unavailable — Data not available.").length).toBeGreaterThanOrEqual(2);
    });
    expect(screen.queryByText(/Loading CPU Multiprecision Mix/i)).not.toBeInTheDocument();
  });

  it("keeps analysis tabs interactive while detailsLoading", async () => {
    setJobDetailQueryMock({
      data: minimalJobDetailResponse,
      detailsLoading: true,
    });
    renderJobDetail("12345", { is_staff: false }, "tab=metrics");

    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /Device data/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("tab", { name: /Device data/i }));
    expect(screen.getByRole("tab", { name: /Device data/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("does not render Host-level plot intro on the Multiprecision Mix tab", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345", { is_staff: false }, "tab=multiprecisionMix");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    expect(screen.queryByText(/Host-level plot for this job/i)).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "CPU Multiprecision Mix" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "GPU Multiprecision Mix" })).toBeInTheDocument();
  });

  it("shows staff plot error detail controls on Multiprecision Mix when reasons are present", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345", { is_staff: true }, "tab=multiprecisionMix");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: "Show plot error details" })).toHaveLength(2);
    });
    expect(screen.getAllByRole("button", { name: "Copy error detail" })).toHaveLength(2);
  });

  it("renders both multiprecision mix embeds when tab is selected", async () => {
    window.Bokeh = {
      embed: {
        embed_item: vi.fn(() => Promise.resolve()),
      },
    };
    const withMultiprecision = {
      ...minimalJobDetailResponse,
      multiprecision_cpu_plot_item: VALID_BOKEH_JSON_ITEM,
      multiprecision_cpu_unavailable_reason: null,
      multiprecision_gpu_plot_item: VALID_BOKEH_JSON_ITEM,
      multiprecision_gpu_unavailable_reason: null,
    };
    setJobDetailQueryMock({ data: withMultiprecision });

    renderJobDetail("12345", { is_staff: false }, "tab=multiprecisionMix");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job data" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(document.querySelectorAll(".bokeh-embed-wrapper").length).toBe(2);
    });
  });

  it("styles entity and device type links with TextLink classes", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: {
          ...minimalJobDetailResponse.job_data,
          queue: "normal",
        },
        schema: { cpu: ["ctr_a"] },
      },
    });

    renderJobDetail("12345", { is_staff: false }, "tab=device");

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "normal" })).toHaveClass("text-link");
    });
    expect(screen.getByRole("link", { name: "cpu" })).toHaveClass("underline");
  });

  it("syncs tab via history.replaceState helper (not router.replace) when Device data is selected", async () => {
    vi.mocked(replaceTabInHistory).mockClear();
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345");

    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "Device data" })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("tab", { name: "Device data" }));

    expect(nextNavigationMock.router.replace).not.toHaveBeenCalled();
    expect(replaceTabInHistory).toHaveBeenCalledWith(
      "/machine/job/12345/",
      expect.any(URLSearchParams),
      "tab",
      "device",
    );
  });

  it("shows large-job load notice at the top of the Device data tab", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345");

    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "Device data" })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("tab", { name: "Device data" }));
    expect(
      screen.getByText(
        /Large jobs with many samples may take a long time to load\. Please report any timeouts to support\./i,
      ),
    ).toBeInTheDocument();
  });

  it("formats avg_cpuusage as job-total out of ncores", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        job_data: { ...minimalJobDetailResponse.job_data, ncores: 4608 },
        metrics_list: [
          {
            metric: "avg_cpuusage",
            value: 3445.05,
            units: "#cores",
            no_data_reason: null,
          },
        ],
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("3,445.05 out of 4,608.00")).toBeInTheDocument();
    });
  });

  it("shows decoded GPU clock throttle flag text instead of numeric mask", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "max_gpu_clock_event_reasons",
            value: 7,
            units: "#",
            no_data_reason: null,
          },
        ],
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(
        screen.getByText("GPU idle, Application clocks setting, SW power cap"),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText("7.00")).not.toBeInTheDocument();
    expect(screen.queryByText("[#]")).not.toBeInTheDocument();
    expect(
      screen.getByText("Peak GPU clock throttling reasons"),
    ).toBeInTheDocument();
  });

  it("decodes gpu_clock_reasons_or into named throttle flags like the peak mask", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "gpu_clock_reasons_or",
            value: 0x4 | 0x40,
            units: "#",
            no_data_reason: null,
          },
        ],
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("SW power cap, HW thermal slowdown")).toBeInTheDocument();
    });
    expect(screen.queryByText("68.00")).not.toBeInTheDocument();
    expect(screen.queryByText("[#]")).not.toBeInTheDocument();
    expect(
      screen.getByText("GPU clock throttling reasons seen during job"),
    ).toBeInTheDocument();
  });

  it("formats detail_gpu_util_mean as value out of gpu_count times 100", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        gpu_count: 40,
        metrics_list: [
          {
            metric: "detail_gpu_util_mean",
            value: 2552.256,
            units: "%",
            no_data_reason: null,
          },
        ],
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("2,552.26 out of 4,000.00")).toBeInTheDocument();
    });
  });

  it("shows CPU watt-hours at the top of Resources when present and job has no GPUs", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        gpu_count: null,
        metrics_list: [
          {
            metric: "job_cpu_gpu_watt_hours",
            value: 12.5,
            units: "Wh",
            no_data_reason: null,
          },
        ],
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("CPU Watt Hours for Job")).toBeInTheDocument();
      expect(screen.queryByText("CPU+GPU Watt Hours for Job")).not.toBeInTheDocument();
      expect(screen.getByText(/12\.50\s*Wh/)).toBeInTheDocument();
    });
  });

  it("shows CPU+GPU watt-hours at the top of Resources when present and job has GPUs", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        gpu_count: 4,
        metrics_list: [
          {
            metric: "job_cpu_gpu_watt_hours",
            value: 12.5,
            units: "Wh",
            no_data_reason: null,
          },
        ],
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("CPU+GPU Watt Hours for Job")).toBeInTheDocument();
      expect(screen.getByText(/12\.50\s*Wh/)).toBeInTheDocument();
    });
  });

  it("renders multi-column Processes table for object proc_list entries", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        proc_list: [
          {
            host: "c001",
            proc: "streams_2.exe",
            uid: 1001,
            vm_peak: 8192,
            vm_hwm: 4096,
            vm_stk: 128,
            vm_exe: 256,
            vm_lib: 512,
            threads: 4,
          },
          {
            host: "c002",
            proc: "streams_2.exe",
            uid: 1001,
            vm_peak: 4096,
            vm_hwm: 2048,
            vm_stk: 64,
            vm_exe: 128,
            vm_lib: 256,
            threads: 2,
          },
        ],
      },
    });
    renderJobDetail("12345", { is_staff: false }, "tab=processes");
    await waitFor(() => {
      expect(screen.getByText("streams_2.exe")).toBeInTheDocument();
      expect(screen.getByText(/2(?:\.00)? hosts/i)).toBeInTheDocument();
      expect(screen.getByText(/avg HWM: 3\.00 MB/i)).toBeInTheDocument();
      expect(screen.getByText(/avg Peak VM: 6\.00 MB/i)).toBeInTheDocument();
      expect(screen.queryByText(/\bkB\b/i)).not.toBeInTheDocument();
    });
    // Expand host table so columnheaders mount (closed Collapsible omits them).
    fireEvent.click(screen.getByText("streams_2.exe"));
    await waitFor(() => {
      expect(screen.getByRole("columnheader", { name: /^Host$/i })).toBeInTheDocument();
      expect(
        screen.getByRole("columnheader", { name: /^Peak VM \(MB\)$/i }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("columnheader", { name: /^HWM \(MB\)$/i }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("columnheader", { name: /^UID$/i }),
      ).not.toBeInTheDocument();
      expect(screen.getByRole("cell", { name: "8.00" })).toBeInTheDocument();
      expect(screen.getAllByRole("cell", { name: "4.00" }).length).toBeGreaterThanOrEqual(1);
    });
  });

  it("shows Summary metric help strip with VariableInfoLabel fallbacks", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse });
    renderJobDetail("12345", { is_staff: false }, "tab=summary");
    await waitFor(() => {
      expect(screen.getByText(/Metric help/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Help: cpu/i })).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: /Help: summary_hardware_error_rates/i }),
      ).toBeInTheDocument();
    });
  });

  it("combines DP and SP effective vector width into one Metrics row", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        metrics_list: [
          {
            metric: "avg_vector_width_64b",
            type: "pmc",
            value: 12,
            units: null,
            no_data_reason: null,
          },
          {
            metric: "avg_vector_width_32b",
            type: "pmc",
            value: 8,
            units: null,
            no_data_reason: null,
          },
        ],
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("Effective vector width (DP / SP)")).toBeInTheDocument();
      expect(screen.getByText("12.00 / 8.00")).toBeInTheDocument();
    });
    expect(screen.queryByText("Effective vector width (double precision)")).not.toBeInTheDocument();
    const cpuSection = screen.getByRole("heading", { name: "CPU", level: 3 }).parentElement;
    expect(cpuSection?.textContent).toContain("Effective vector width (DP / SP)");
  });

  it("labels dual FSIO rows as Lustre and NFS", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        fsio: {
          llite: [10, 20, 1, 2],
          nfs: [3, 4, 0.5, 1],
        },
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("Lustre")).toBeInTheDocument();
      expect(screen.getByText("NFS")).toBeInTheDocument();
    });
  });

  it("labels BeeGFS FSIO rows alongside Lustre and NFS", async () => {
    setJobDetailQueryMock({
      data: {
        ...minimalJobDetailResponse,
        fsio: {
          llite: [10, 20, 1, 2],
          nfs: [3, 4, 0.5, 1],
          beegfs: [5, 6, 0.2, 3],
        },
      },
    });
    renderJobDetail("12345");
    await waitFor(() => {
      expect(screen.getByText("Lustre")).toBeInTheDocument();
      expect(screen.getByText("NFS")).toBeInTheDocument();
      expect(screen.getByText("BeeGFS")).toBeInTheDocument();
    });
  });

  it("deep-links to Device data without full-page skeleton when data exists", async () => {
    setJobDetailQueryMock({ data: minimalJobDetailResponse, initialLoading: false });
    renderJobDetail("12345", { is_staff: false }, "tab=device");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job overview" })).toBeInTheDocument();
    });
    expect(screen.queryByLabelText("Loading job detail")).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Device data" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });
});

describe("jobPlotStatesEqual", () => {
  it("returns true when only nested object identities differ but payload matches", () => {
    const a = {
      summary_plot: {
        loading: false,
        plotItem: { doc: { id: "1" }, root_ids: ["r"] },
        unavailableReason: null,
      },
      roofline: { loading: true, plotItem: null, unavailableReason: null },
      gpu_roofline: { loading: true, plotItem: null, unavailableReason: null },
    };
    const b = {
      summary_plot: {
        loading: false,
        plotItem: { doc: { id: "1" }, root_ids: ["r"] },
        unavailableReason: null,
      },
      roofline: { loading: true, plotItem: null, unavailableReason: null },
      gpu_roofline: { loading: true, plotItem: null, unavailableReason: null },
    };
    expect(a.summary_plot.plotItem).not.toBe(b.summary_plot.plotItem);
    expect(jobPlotStatesEqual(a, b)).toBe(true);
  });

  it("returns false when loading flips for one plot", () => {
    const a = {
      summary_plot: { loading: true, plotItem: null, unavailableReason: null },
      roofline: { loading: true, plotItem: null, unavailableReason: null },
      gpu_roofline: { loading: true, plotItem: null, unavailableReason: null },
    };
    const b = {
      ...a,
      summary_plot: { loading: false, plotItem: { x: 1 }, unavailableReason: null },
    };
    expect(jobPlotStatesEqual(a, b)).toBe(false);
  });
});

describe("jobPlotEntryEqual", () => {
  it("compares plotItem by structure when references differ", () => {
    const p = { loading: false, plotItem: { a: 1 }, unavailableReason: null };
    const q = { loading: false, plotItem: { a: 1 }, unavailableReason: null };
    expect(p.plotItem).not.toBe(q.plotItem);
    expect(jobPlotEntryEqual(p, q)).toBe(true);
  });
});

describe("mergeProgressiveJobPlotsState", () => {
  it("marks keys in loading_plots as loading and applies completed plot fields", () => {
    const prev = {
      summary_plot: { loading: true, plotItem: null, unavailableReason: null },
      roofline: { loading: true, plotItem: null, unavailableReason: null },
      gpu_roofline: { loading: true, plotItem: null, unavailableReason: null },
    };
    const resp = {
      status: "partial",
      progressive: true,
      loading_plots: ["roofline", "gpu_roofline"],
      mplot_item: { doc: {}, root_ids: ["s"] },
      mplot_unavailable_reason: null,
    };
    const next = mergeProgressiveJobPlotsState(prev, resp);
    expect(next.summary_plot).toEqual({
      loading: false,
      plotItem: { doc: {}, root_ids: ["s"] },
      unavailableReason: null,
    });
    expect(next.roofline.loading).toBe(true);
    expect(next.gpu_roofline.loading).toBe(true);
  });

  it("retains prior plotItem for plots still listed in loading_plots", () => {
    const prev = {
      summary_plot: { loading: false, plotItem: { a: 1 }, unavailableReason: null },
      roofline: { loading: true, plotItem: null, unavailableReason: null },
      gpu_roofline: { loading: true, plotItem: null, unavailableReason: null },
    };
    const resp = {
      loading_plots: ["roofline", "gpu_roofline"],
      mplot_item: { a: 2 },
      mplot_unavailable_reason: null,
    };
    const next = mergeProgressiveJobPlotsState(prev, resp);
    expect(next.summary_plot.plotItem).toEqual({ a: 2 });
  });

  describe("smoke harness hooks", () => {
    beforeEach(() => {
      setJobDetailQueryMock({ data: minimalJobDetailResponse });
      mockAllPlotCallsReady();
    });

    afterEach(() => {
      vi.mocked(useJobDetailQuery).mockReset();
      vi.mocked(useJobPlotsQuery).mockReset();
    });

    it("is ready with the jid and one Hosts row per host_list entry", async () => {
      setJobDetailQueryMock({
        data: { ...minimalJobDetailResponse, host_list: ["c001", "c002"] },
      });
      const view = renderJobDetail("12345", { is_staff: false }, "tab=execHosts");
      await waitFor(() => expectSinglePageState(view.container, "ready"));
      expect(screen.getByTestId("job-detail-jid")).toHaveTextContent("12345");
      expect(screen.getAllByTestId("job-detail-hosts-row").map((r) => r.textContent)).toEqual([
        "c001",
        "c002",
      ]);
    });

    it("marks an empty host list", async () => {
      renderJobDetail("12345", { is_staff: false }, "tab=execHosts");
      expect(await screen.findByTestId("job-detail-hosts-empty")).toHaveTextContent(
        "Data not available.",
      );
    });

    it.each([
      ["loading", { initialLoading: true, data: null }],
      ["loading", { detailsLoading: true }],
      ["loading", { detailBusy: true }],
      ["error", { error: "Job not found", data: null }],
    ] as const)("marks data-page-state=%s", (state, overrides) => {
      setJobDetailQueryMock({ data: minimalJobDetailResponse, ...overrides } as never);
      const view = renderJobDetail("12345");
      expectSinglePageState(view.container, state);
    });
  });
});

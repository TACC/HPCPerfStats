import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, it, vi } from "vitest";
import { axeSeriousViolations } from "@test/vitest/axe-test-utils";
import JobList from "../JobList";
import { useJobListQuery } from "@/hooks/use-job-list";
import { useJobListFilterOptions } from "@/hooks/use-job-list-filter-options";
import { useJobListHistograms } from "@/hooks/use-job-list-histograms";
import { renderWithProviders } from "@test/vitest/test-utils/render-with-providers";
import { nextNavigationMock } from "@test/vitest/test-utils/next-navigation-state";
import { VALID_BOKEH_JSON_ITEM } from "@test/vitest/test-utils/bokeh-fixtures";
import type { MetricHistStatusMap } from "@/types/view-models";
import { expectSinglePageState } from "@test/vitest/test-utils/page-state";

vi.mock("@/hooks/use-job-list", () => ({
  useJobListQuery: vi.fn(),
}));

vi.mock("@/hooks/use-job-list-filter-options", () => ({
  useJobListFilterOptions: vi.fn(),
}));

vi.mock("@/hooks/use-job-list-histograms", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/hooks/use-job-list-histograms")>();
  return {
    ...actual,
    useJobListHistograms: vi.fn(),
  };
});

const defaultMetricHistStatus: MetricHistStatusMap = {
  runtime: { loading: false, error: null },
  nhosts: { loading: false, error: null },
  queue_wait: { loading: false, error: null },
};

function setJobListQueryMock(
  overrides: Partial<ReturnType<typeof useJobListQuery>> = {},
) {
  vi.mocked(useJobListQuery).mockReturnValue({
    data: null,
    error: null,
    initialLoading: false,
    tableBusy: false,
    jobsFetching: false,
    refetch: vi.fn(),
    ...overrides,
  });
}

function setJobListFilterOptionsMock(
  overrides: Partial<ReturnType<typeof useJobListFilterOptions>> = {},
) {
  vi.mocked(useJobListFilterOptions).mockReturnValue({
    filterOptions: null,
    error: null,
    optionsLoading: false,
    ...overrides,
  });
}

function setJobListHistogramsMock(
  overrides: Partial<ReturnType<typeof useJobListHistograms>> = {},
) {
  vi.mocked(useJobListHistograms).mockReturnValue({
    histograms: null,
    metricHistStatus: defaultMetricHistStatus,
    batchError: null,
    sampleMeta: { nj: null, histogramNj: null, histogramSampled: false },
    histogramsUpdating: false,
    setMetricHistStatus: vi.fn(),
    ...overrides,
  });
}

function renderJobList(initialPath = "/jobs", session = { is_staff: false }) {
  return renderWithProviders(<JobList />, {
    session,
    initialPath,
    withNavigationSync: true,
  });
}

describe("JobList", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.mocked(useJobListQuery).mockReset();
    vi.mocked(useJobListFilterOptions).mockReset();
    vi.mocked(useJobListHistograms).mockReset();
  });

  beforeEach(() => {
    setJobListQueryMock();
    setJobListFilterOptionsMock();
    setJobListHistogramsMock();
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation((query) => ({
        matches: true,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });
  });

  it("shows loading indicator while fetching", () => {
    setJobListQueryMock({ initialLoading: true });

    renderJobList();
    expect(screen.getByRole("status", { name: /loading job list/i })).toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
  });

  it("shows table headers during initial load with placeholder session", () => {
    setJobListQueryMock({ initialLoading: true });
    renderWithProviders(<JobList />, {
      session: { logged_in: true, username: "", is_staff: false, machine_name: "" },
      initialPath: "/jobs",
      withNavigationSync: true,
    });
    expect(screen.getByRole("columnheader", { name: /job id/i })).toBeInTheDocument();
    expect(screen.queryByRole("columnheader", { name: /sample count/i })).not.toBeInTheDocument();
  });

  it("does not block table pointer events while tableBusy", async () => {
    setJobListQueryMock({
      tableBusy: true,
      data: {
        job_list: [
          {
            jid: 1,
            performance: {
              label: "Metrics & Plots available",
              tone: "success",
              aria_label: "Performance: Metrics & Plots available",
              sort_rank: 0,
            },
            username: "alice",
            account: "acct",
            start_time: "2024-01-01T00:00:00Z",
            end_time: "2024-01-01T01:00:00Z",
            runtime: 3600,
            queue: "normal",
            jobname: "job1",
            state: "COMPLETED",
            ncores: 32,
            nhosts: 2,
            node_hrs: 64,
          },
        ],
        nj: 1,
        aggregates: { total_node_hours: 64 },
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
    });
    const table = document.getElementById("job-list-table");
    expect(table).toBeTruthy();
    expect(table?.className).not.toContain("pointer-events-none");
    expect(table).toHaveAttribute("aria-busy", "true");
  });

  it("uses document-scroll table without nested max-h virtualizer", async () => {
    setJobListQueryMock({
      data: {
        job_list: [
          {
            jid: "12345",
            performance: {
              label: "OK",
              tone: "success",
              aria_label: "OK",
            },
            username: "alice",
            account: "acct",
            start_time: "2024-01-01T00:00:00Z",
            end_time: "2024-01-01T01:00:00Z",
            runtime: 3600,
            queue: "normal",
            jobname: "job1",
            state: "COMPLETED",
            ncores: 32,
            nhosts: 2,
            node_hrs: 64,
          },
        ],
        nj: 1,
        aggregates: {},
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "12345" })).toBeInTheDocument();
    });
    const jobLink = screen.getByRole("link", { name: "12345" });
    expect(jobLink).toHaveAttribute("href", expect.stringMatching(/\/machine\/job\/12345\/?$/));
    const table = document.getElementById("job-list-table");
    expect(table?.innerHTML ?? "").not.toMatch(/max-h-\[70vh\]/);
    expect(table?.querySelector("[style*='absolute']")).toBeNull();
  });

  it("keeps job TextLink hit-testable while tableBusy and histogramsUpdating", async () => {
    setJobListQueryMock({
      data: {
        job_list: [
          {
            jid: "999",
            performance: {
              label: "OK",
              tone: "success",
              aria_label: "OK",
            },
            username: "bob",
            account: "acct",
            start_time: "2024-01-01T00:00:00Z",
            end_time: "2024-01-01T01:00:00Z",
            runtime: 3600,
            queue: "normal",
            jobname: "job9",
            state: "COMPLETED",
            ncores: 1,
            nhosts: 1,
            node_hrs: 1,
          },
        ],
        nj: 1,
        aggregates: {},
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
      tableBusy: true,
    });
    setJobListHistogramsMock({ histogramsUpdating: true });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "999" })).toBeInTheDocument();
    });
    const table = document.getElementById("job-list-table");
    expect(table?.className).not.toContain("pointer-events-none");
    expect(screen.getByRole("link", { name: "999" })).toHaveAttribute(
      "href",
      expect.stringMatching(/\/machine\/job\/999\/?$/),
    );
  });

  it("shows updating distributions banner while histograms refresh", async () => {
    setJobListQueryMock({
      data: {
        job_list: [],
        nj: 10,
        aggregates: {},
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });
    setJobListHistogramsMock({ histogramsUpdating: true });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByText("Updating distributions…")).toBeInTheDocument();
    });
  });

  it("enables histogram fetch by default without expanding distributions", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query) => ({
        matches: query.includes("min-width: 1024px"),
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({
      data: {
        job_list: [],
        nj: 0,
        aggregates: {},
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });

    renderJobList("/jobs");

    await waitFor(() => {
      const lastCall = vi.mocked(useJobListHistograms).mock.calls.at(-1);
      expect(lastCall?.[2]).toBe(true);
    });

    expect(
      screen.getByRole("button", { name: /distributions for this job selection/i }),
    ).toHaveAttribute("aria-expanded", "true");
  });

  it("uses sticky in-page z-index on table headers, not modal tier", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: query.includes("min-width: 1024px"),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({
      data: {
        job_list: [{ jid: "job1", username: "u", account: "p", start_time: "", end_time: "", runtime: 1, queue: "q", state: "COMPLETED", ncores: 1, nhosts: 1, node_hrs: 1 }],
        nj: 1,
        aggregates: {},
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByRole("table")).toBeInTheDocument();
    });

    const headerRow = screen.getAllByRole("columnheader")[0]?.closest("thead");
    expect(headerRow?.className).toContain("z-[var(--z-sticky-inpage)]");
    expect(headerRow?.className).not.toContain("z-[1010]");
  });

  it("measures narrow sticky Jobs/Charts chrome into --job-list-sticky-chrome-h", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: query.includes("min-width: 1024px") ? false : true,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeEventListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    const rectSpy = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (
      this: Element,
    ) {
      if (this.classList.contains("sticky")) {
        return {
          height: 56,
          width: 320,
          top: 0,
          left: 0,
          right: 320,
          bottom: 56,
          x: 0,
          y: 0,
          toJSON: () => ({}),
        };
      }
      return {
        height: 0,
        width: 0,
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      };
    });

    setJobListQueryMock({
      data: {
        job_list: [{ jid: "job1", username: "u", account: "p", start_time: "", end_time: "", runtime: 1, queue: "q", state: "COMPLETED", ncores: 1, nhosts: 1, node_hrs: 1 }],
        nj: 1,
        aggregates: {},
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });

    renderJobList();

    await waitFor(() => {
      const table = document.getElementById("job-list-table");
      expect(table?.style.getPropertyValue("--job-list-sticky-chrome-h")).toBe("56px");
    });

    const headerRow = screen.getAllByRole("columnheader")[0]?.closest("thead");
    expect(headerRow?.className).toContain("max-lg:[&_th]:top-[var(--job-list-sticky-chrome-h,0px)]");
    expect(document.getElementById("job-list-table")?.className).toContain(
      "max-lg:scroll-mt-[calc(var(--job-list-sticky-chrome-h,0px)+2.5rem)]",
    );

    rectSpy.mockRestore();
  });

  it("shows date queue and sort together in active filters after browse normalization", async () => {
    setJobListQueryMock({
      data: {
        job_list: [],
        nj: 0,
        aggregates: {},
        qname: "Jobs for date 2024-01-15",
        order_by: "-runtime",
        filter_summary: ["Queue: normal"],
        pagination: { page: 1, num_pages: 1 },
      },
    });

    renderJobList("/jobs?end_time__date=2024-01-15&queue=normal&order_by=-runtime");

    await waitFor(() => {
      const region = screen.getByRole("region", { name: /active search filters/i });
      expect(within(region).getByText(/Job end date: 2024-01-15/)).toBeInTheDocument();
      expect(within(region).getByText(/normal/)).toBeInTheDocument();
      expect(within(region).getByText(/Sort:/)).toBeInTheDocument();
    });
  });

  it("renders table sort links while filter options are still loading", async () => {
    setJobListQueryMock({
      data: {
        job_list: [
          {
            jid: 1,
            performance: {
              label: "Metrics & Plots available",
              tone: "success",
              aria_label: "Performance: Metrics & Plots available",
              sort_rank: 0,
            },
            username: "alice",
            account: "acct",
            start_time: "2024-01-01T00:00:00Z",
            end_time: "2024-01-01T01:00:00Z",
            runtime: 3600,
            queue: "normal",
            jobname: "job1",
            state: "COMPLETED",
            ncores: 32,
            nhosts: 2,
            node_hrs: 64,
          },
        ],
        nj: 1,
        aggregates: { total_node_hours: 64 },
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });
    setJobListFilterOptionsMock({ optionsLoading: true, filterOptions: null });

    renderJobList("/jobs");

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /Performance data/i })).toBeInTheDocument();
    });
    expect(screen.getByRole("table")).toBeInTheDocument();
  });

  it("shows histogram batch error text in the alert", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query) => ({
        matches: query.includes("min-width: 1024px") ? false : true,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({ data:{
      job_list: [],
      nj: 0,
      aggregates: {},
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });
    setJobListHistogramsMock({
      metricHistStatus: {
        runtime: { loading: false, error: "Server unavailable." },
        nhosts: { loading: false, error: "Server unavailable." },
        queue_wait: { loading: false, error: "Server unavailable." },
      },
      batchError: "Server unavailable.",
    });

    renderJobList("/jobs?view=charts");

    await waitFor(() => {
      expect(screen.getByText(/Some histograms could not be loaded/i)).toBeInTheDocument();
    });
    expect(screen.getByText("Server unavailable.")).toBeInTheDocument();
  });

  it("shows no-jobs histogram message in the alert", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query) => ({
        matches: query.includes("min-width: 1024px") ? false : true,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({ data:{
      job_list: [],
      nj: 0,
      aggregates: {},
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });
    setJobListHistogramsMock({
      metricHistStatus: {
        runtime: { loading: false, error: "No jobs matched this query." },
        nhosts: { loading: false, error: "No jobs matched this query." },
        queue_wait: { loading: false, error: "No jobs matched this query." },
      },
      batchError: "No jobs matched this query.",
    });

    renderJobList("/jobs?view=charts");

    await waitFor(() => {
      expect(screen.getByText(/Some histograms could not be loaded/i)).toBeInTheDocument();
    });
    expect(screen.getByText("No jobs matched this query.")).toBeInTheDocument();
  });

  it("renders basic job list data", async () => {
    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 1,
      aggregates: { total_node_hours: 64 },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });


    const view = renderJobList();

    await waitFor(() => {
      expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
    });
    expect(await axeSeriousViolations(view.container)).toEqual([]);
    expect(
      screen.getByRole("button", { name: /distributions for this job selection/i }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /jump to histograms/i })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /continue to job table/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Performance data/i })).toBeInTheDocument();
    const tableHeaders = within(screen.getByRole("table")).getAllByRole("columnheader");
    expect(tableHeaders[tableHeaders.length - 1].textContent.trim()).toBe("name");
    expect(screen.getByText("job1")).toBeInTheDocument();
    expect(screen.getByText("COMPLETED")).toBeInTheDocument();
    expect(screen.getByText("Metrics & Plots available")).toBeInTheDocument();
    expect(screen.getByText("01:00:00")).toBeInTheDocument();
    expect(screen.queryByText("3,600.00")).not.toBeInTheDocument();
  });

  it("places nodes, cores, and HH:MM:SS runtime immediately after Project", async () => {
    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 1,
      aggregates: { total_node_hours: 64 },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
    });

    const tableHeaders = within(screen.getByRole("table")).getAllByRole("columnheader");
    const labels = tableHeaders.map((header) =>
      (header.textContent || "").replace(/[↑↓]/g, "").trim(),
    );
    const projectIdx = labels.findIndex((label) => /^project$/i.test(label));
    expect(projectIdx).toBeGreaterThanOrEqual(0);
    expect(labels.slice(projectIdx, projectIdx + 4)).toEqual([
      "Project",
      "nodes",
      "cores",
      "run time (HH:MM:SS)",
    ]);
    expect(labels).not.toContain("run time (s)");

    const dataRow = within(screen.getByRole("table")).getAllByRole("row")[1];
    const cells = within(dataRow).getAllByRole("cell");
    expect(cells[projectIdx + 1].textContent).toBe("2.00");
    expect(cells[projectIdx + 2].textContent).toBe("32.00");
    expect(cells[projectIdx + 3].textContent).toBe("01:00:00");
  });

  it("renders desktop distributions above Refine this list", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: query.includes("min-width: 1024px"),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({
      data: {
        job_list: [],
        nj: 0,
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });
    setJobListFilterOptionsMock({
      filterOptions: {
        queues: ["normal"],
        states: ["COMPLETED"],
        usernames: [],
        accounts: [],
        performance_statuses: [],
      },
    });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /refine this list/i })).toBeInTheDocument();
    });

    const distributions = document.getElementById("job-list-distributions");
    const refine = screen.getByRole("button", { name: /refine this list/i });
    expect(distributions).toBeTruthy();
    expect(
      distributions!.compareDocumentPosition(refine) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("shows Sample Count as the second column for staff users", async () => {
    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          sample_count: 1234,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 1,
      aggregates: { total_node_hours: 64 },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList("/jobs", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
    });
    const tableHeaders = within(screen.getByRole("table")).getAllByRole("columnheader");
    expect(tableHeaders[1].textContent.trim()).toBe("Sample count");
    expect(screen.getByText("1,234.00")).toBeInTheDocument();
  });

  it("shows mean queue wait for staff when aggregates include it", async () => {
    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          sample_count: 10,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 1,
      aggregates: {
        total_node_hours: 64,
        queue_wait_mean_hours: 1.25,
      },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList("/jobs", { is_staff: true });

    await waitFor(() => {
      expect(screen.getByText(/Mean queue wait \(all matching jobs\):/)).toBeInTheDocument();
    });
    expect(screen.getByText(/1\.25 hours/)).toBeInTheDocument();
  });

  it("does not show queue wait summary lines for non-staff even if aggregates would include them", async () => {
    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 1,
      aggregates: {
        total_node_hours: 64,
        queue_wait_mean_hours: 1.25,
      },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList("/jobs", { is_staff: false });

    await waitFor(() => {
      expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
    });
    expect(screen.queryByText(/Mean queue wait \(all matching jobs\):/)).not.toBeInTheDocument();
  });

  it("hides Sample Count column for non-staff users", async () => {
    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 1,
      aggregates: { total_node_hours: 64 },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList("/jobs", { is_staff: false });

    await waitFor(() => {
      expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
    });
    expect(screen.queryByRole("columnheader", { name: "Sample Count" })).not.toBeInTheDocument();
  });

  it("on narrow viewports shows Jobs and Charts tabs with distributions open by default", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query) => ({
        matches: query.includes("min-width: 1024px") ? false : true,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 1,
      aggregates: { total_node_hours: 64 },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });
    setJobListHistogramsMock({
      histograms: [
        {
          metric: "runtime",
          title: "Runtime",
          plot_item_thumb: VALID_BOKEH_JSON_ITEM,
          plot_item_full: VALID_BOKEH_JSON_ITEM,
          plot_unavailable_reason: null,
        },
      ],
    });

    const view = renderJobList();

    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /^jobs$/i })).toBeInTheDocument();
    });
    expect(screen.getByRole("tab", { name: /^charts$/i })).toBeInTheDocument();

    const distSection = document.getElementById("job-list-distributions");
    expect(distSection).toBeTruthy();
    expect(distSection).not.toHaveAttribute("hidden");

    await waitFor(() => {
      expect(document.querySelector(".histogram-thumbnails-grid")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("link", { name: /jump to histograms/i }));

    // Jump keeps users on the always-visible Distributions panel (no Charts tab navigation).
    expect(nextNavigationMock.router.replace).not.toHaveBeenCalled();

    view.unmount();
    renderJobList("/jobs?view=charts");

    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /^charts$/i })).toHaveAttribute("aria-selected", "true");
    });
    await waitFor(() => {
      expect(document.getElementById("job-list-distributions")).toBeTruthy();
    });
    await waitFor(() => {
      expect(document.querySelector(".histogram-thumbnails-grid")).toBeTruthy();
    });
  });

  it("has no serious axe violations on charts tab with histograms", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query) => ({
        matches: query.includes("min-width: 1024px") ? false : true,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({ data:{
      job_list: [],
      nj: 0,
      aggregates: {},
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });
    setJobListHistogramsMock({
      histograms: [
        {
          metric: "runtime",
          title: "Runtime",
          plot_item_thumb: VALID_BOKEH_JSON_ITEM,
          plot_item_full: VALID_BOKEH_JSON_ITEM,
          plot_unavailable_reason: null,
        },
      ],
    });

    const view = renderJobList("/jobs?view=charts");

    await waitFor(() => {
      expect(document.querySelector(".histogram-thumbnails-grid")).toBeTruthy();
    });
    expect(await axeSeriousViolations(view.container)).toEqual([]);
  });

  it("shows human summary for year route", async () => {
    setJobListQueryMock({ data:{
      job_list: [],
      nj: 0,
      aggregates: {},
      qname: "Jobs in year 2024",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList("/year/2024");

    await waitFor(() => {
      expect(screen.getByText(/calendar year 2024/i)).toBeInTheDocument();
    });
  });

  it("soft-navigates sort with router.replace scroll:false", async () => {
    setJobListQueryMock({
      data: {
        job_list: [
          {
            jid: 1,
            performance: {
              label: "Metrics & Plots available",
              tone: "success",
              aria_label: "Performance: Metrics & Plots available",
              sort_rank: 0,
            },
            username: "alice",
            account: "acct",
            start_time: "2024-01-01T00:00:00Z",
            end_time: "2024-01-01T01:00:00Z",
            runtime: 3600,
            queue: "normal",
            jobname: "job1",
            state: "COMPLETED",
            ncores: 32,
            nhosts: 2,
            node_hrs: 64,
          },
        ],
        nj: 1,
        aggregates: { total_node_hours: 64 },
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
      },
    });
    renderJobList("/jobs");
    await waitFor(() => {
      expect(screen.getByRole("link", { name: /^User/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("link", { name: /^User/i }));
    expect(nextNavigationMock.router.replace).toHaveBeenCalledWith(
      expect.stringMatching(/order_by=/),
      { scroll: false },
    );
  });

  it("keeps histogram hook params free of order_by/page across soft sort", async () => {
    setJobListQueryMock({
      data: {
        job_list: [
          {
            jid: 1,
            performance: {
              label: "Metrics & Plots available",
              tone: "success",
              aria_label: "Performance: Metrics & Plots available",
              sort_rank: 0,
            },
            username: "alice",
            account: "acct",
            start_time: "2024-01-01T00:00:00Z",
            end_time: "2024-01-01T01:00:00Z",
            runtime: 3600,
            queue: "normal",
            jobname: "job1",
            state: "COMPLETED",
            ncores: 32,
            nhosts: 2,
            node_hrs: 64,
          },
        ],
        nj: 1,
        aggregates: { total_node_hours: 64 },
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 1 },
        filter_summary: ["Queue: normal"],
      },
    });
    renderJobList("/jobs?end_time__date=2024-01-15&queue=normal&order_by=-end_time");

    await waitFor(() => {
      expect(vi.mocked(useJobListHistograms).mock.calls.length).toBeGreaterThan(0);
    });

    const firstHistParams = vi.mocked(useJobListHistograms).mock.calls.at(-1)?.[0] as Record<
      string,
      string
    >;
    expect(firstHistParams).not.toHaveProperty("order_by");
    expect(firstHistParams).not.toHaveProperty("page");
    expect(firstHistParams).toMatchObject({
      end_time__date: "2024-01-15",
      queue: "normal",
    });

    fireEvent.click(screen.getByRole("link", { name: /^User/i }));
    await waitFor(() => {
      expect(nextNavigationMock.router.replace).toHaveBeenCalled();
    });

    const afterSortParams = vi.mocked(useJobListHistograms).mock.calls.at(-1)?.[0] as Record<
      string,
      string
    >;
    expect(afterSortParams).not.toHaveProperty("order_by");
    expect(afterSortParams).not.toHaveProperty("page");
    expect(afterSortParams).toEqual(firstHistParams);

    fireEvent.click(screen.getByRole("link", { name: /^start time/i }));
    await waitFor(() => {
      expect(nextNavigationMock.router.replace.mock.calls.length).toBeGreaterThanOrEqual(2);
    });

    const afterSecondSort = vi.mocked(useJobListHistograms).mock.calls.at(-1)?.[0] as Record<
      string,
      string
    >;
    expect(afterSecondSort).not.toHaveProperty("order_by");
    expect(afterSecondSort).not.toHaveProperty("page");
    expect(afterSecondSort).toEqual(firstHistParams);
  });

  it("soft-navigates pagination with router.replace scroll:false", async () => {
    setJobListQueryMock({
      data: {
        job_list: [],
        nj: 100,
        aggregates: {},
        qname: "Jobs",
        order_by: "-end_time",
        pagination: { page: 1, num_pages: 5 },
      },
    });
    renderJobList("/jobs");
    const topNav = await waitFor(() =>
      screen.getByRole("navigation", { name: /Job list pagination \(top\)/i }),
    );
    // PaginationLink renders as role=button (Base UI Button + <a render>).
    const nextLink = within(topNav).getByRole("button", { name: "Next page" });
    fireEvent.click(nextLink);
    expect(nextNavigationMock.router.replace).toHaveBeenCalledWith(
      expect.stringMatching(/page=2/),
      { scroll: false },
    );
  });

  it("keeps pagination chrome on URL page while keepPreviousData still reports old page/sort", async () => {
    // Simulates sort then page under placeholderData: URL already advanced, response lags.
    setJobListQueryMock({
      data: {
        job_list: [],
        nj: 100,
        aggregates: {},
        qname: "Jobs",
        order_by: "-sample_count",
        pagination: { page: 1, num_pages: 5 },
      },
      tableBusy: true,
    });
    renderJobList("/jobs?order_by=-start_time&page=2", { is_staff: true });
    const topNav = await waitFor(() =>
      screen.getByRole("navigation", { name: /Job list pagination \(top\)/i }),
    );
    const page2 = within(topNav).getByRole("button", { name: "Page 2" });
    expect(page2).toHaveAttribute("aria-current", "page");
    const page1 = within(topNav).getByRole("button", { name: "Page 1" });
    expect(page1).not.toHaveAttribute("aria-current");
    const page3 = within(topNav).getByRole("button", { name: "Page 3" });
    expect(page3.getAttribute("href")).toMatch(/order_by=-start_time/);
    expect(page3.getAttribute("href")).toMatch(/page=3/);
  });

  it("soft-navigates sort then page while preserving the new order_by", async () => {
    setJobListQueryMock({
      data: {
        job_list: [],
        nj: 100,
        aggregates: {},
        qname: "Jobs",
        order_by: "-sample_count",
        pagination: { page: 1, num_pages: 5 },
      },
    });
    renderJobList("/jobs?order_by=-sample_count", { is_staff: true });
    await waitFor(() => {
      expect(screen.getByRole("link", { name: /^start time/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("link", { name: /^start time/i }));
    expect(nextNavigationMock.router.replace).toHaveBeenCalledWith(
      expect.stringMatching(/order_by=-start_time/),
      { scroll: false },
    );

    const topNav = screen.getByRole("navigation", { name: /Job list pagination \(top\)/i });
    fireEvent.click(within(topNav).getByRole("button", { name: "Page 2" }));
    const lastReplace =
      nextNavigationMock.router.replace.mock.calls[
        nextNavigationMock.router.replace.mock.calls.length - 1
      ];
    expect(String(lastReplace[0])).toMatch(/order_by=-start_time/);
    expect(String(lastReplace[0])).toMatch(/page=2/);
    expect(lastReplace[1]).toEqual({ scroll: false });
  });

  it("renders pagination controls at the top and the bottom when multiple pages exist", async () => {
    setJobListQueryMock({ data:{
      job_list: [
        {
          jid: 1,
          performance: {
            label: "Metrics & Plots available",
            tone: "success",
            aria_label: "Performance: Metrics & Plots available",
            sort_rank: 0,
          },
          username: "alice",
          account: "acct",
          start_time: "2024-01-01T00:00:00Z",
          end_time: "2024-01-01T01:00:00Z",
          runtime: 3600,
          queue: "normal",
          jobname: "job1",
          state: "COMPLETED",
          ncores: 32,
          nhosts: 2,
          node_hrs: 64,
        },
      ],
      nj: 100,
      aggregates: { total_node_hours: 6400 },
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 5 },
    } });

    renderJobList();

    await waitFor(() => {
      expect(
        screen.getByRole("navigation", { name: /Job list pagination \(top\)/i }),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByRole("navigation", { name: /Job list pagination \(bottom\)/i }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("First")).toHaveLength(2);
    expect(screen.getAllByText("Last")).toHaveLength(2);
  });

  it("does not render any pagination control when only a single page exists", async () => {
    setJobListQueryMock({ data:{
      job_list: [],
      nj: 0,
      aggregates: {},
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByText("Jobs = 0")).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("navigation", { name: /Job list pagination/i }),
    ).not.toBeInTheDocument();
  });

  describe("default first-click sort direction", () => {
    function jobRow(extra = {}) {
      return {
        jid: 1,
        sample_count: 1234,
        performance: {
          label: "Metrics & Plots available",
          tone: "success",
          aria_label: "Performance: Metrics & Plots available",
          sort_rank: 0,
        },
        username: "alice",
        account: "acct",
        start_time: "2024-01-01T00:00:00Z",
        end_time: "2024-01-01T01:00:00Z",
        runtime: 3600,
        queue: "normal",
        jobname: "job1",
        state: "COMPLETED",
        ncores: 32,
        nhosts: 2,
        node_hrs: 64,
        ...extra,
      };
    }

    function mockJobListWithOrderBy(orderBy: string) {
      setJobListQueryMock({
        data: {
          job_list: [jobRow()],
          nj: 1,
          aggregates: { total_node_hours: 64 },
          qname: "Jobs",
          order_by: orderBy,
          pagination: { page: 1, num_pages: 1 },
        },
      });
    }

    function getOrderByFromHref(link) {
      const href = link.getAttribute("href") || "";
      const query = href.includes("?") ? href.split("?")[1] : "";
      return new URLSearchParams(query).get("order_by");
    }

    it("first click on Sample Count sorts descending (largest first)", async () => {
      mockJobListWithOrderBy("-end_time");
      renderJobList("/jobs", { is_staff: true });

      await waitFor(() => {
        expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
      });

      const link = screen.getByRole("link", { name: /Sample Count/i });
      expect(getOrderByFromHref(link)).toBe("-sample_count");
    });

    it("first click on Performance Data sorts so Metrics & Plots available is first (ascending)", async () => {
      mockJobListWithOrderBy("-end_time");
      renderJobList("/jobs", { is_staff: false });

      await waitFor(() => {
        expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
      });

      const link = screen.getByRole("link", { name: /Performance Data/i });
      expect(getOrderByFromHref(link)).toBe("performance_sort_rank");
    });

    it("toggles Performance Data direction when already sorted ascending", async () => {
      mockJobListWithOrderBy("performance_sort_rank");
      renderJobList("/jobs?order_by=performance_sort_rank", { is_staff: false });

      await waitFor(() => {
        expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
      });

      const link = screen.getByRole("link", { name: /Performance Data/i });
      expect(getOrderByFromHref(link)).toBe("-performance_sort_rank");
    });

    it("toggles Sample Count direction when already sorted descending", async () => {
      mockJobListWithOrderBy("-sample_count");
      renderJobList("/jobs?order_by=-sample_count", { is_staff: true });

      await waitFor(() => {
        expect(screen.getByText("Jobs = 1")).toBeInTheDocument();
      });

      const link = screen.getByRole("link", { name: /Sample Count/i });
      expect(getOrderByFromHref(link)).toBe("sample_count");
    });
  });

  it("hides histogram unavailable details and copy for non-staff users", async () => {
    setJobListQueryMock({ data:{
      job_list: [],
      nj: 0,
      aggregates: {},
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });
    setJobListHistogramsMock({
      histograms: [
        {
          metric: "runtime",
          title: "Runtime",
          plot_item_thumb: null,
          plot_item_full: null,
          plot_unavailable_reason:
            "No histogram data available for metric 'runtime' in this query.",
        },
      ],
    });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByText("Jobs = 0")).toBeInTheDocument();
    });

    await waitFor(() => {
      expect(
        screen.getAllByText("Unavailable — Data not available.").length,
      ).toBeGreaterThan(0);
    });
    expect(
      screen.queryByText("No histogram data available for metric 'runtime' in this query."),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Show plot error details" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Copy error detail" })).not.toBeInTheDocument();
  });

  it("hides error detail and copy controls in mobile histogram view for non-staff", async () => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation(() => ({
        matches: true,
        media: "",
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });

    setJobListQueryMock({ data:{
      job_list: [],
      nj: 0,
      aggregates: {},
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    } });

    renderJobList();

    await waitFor(() => {
      expect(screen.getByText("Jobs = 0")).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: "Show plot error details" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Copy error detail" })).not.toBeInTheDocument();
  });

  describe("smoke harness hooks", () => {
    const twoJobs = {
      job_list: [
        { jid: 101, username: "alice", performance: null },
        { jid: 102, username: "bob", performance: null },
      ],
      nj: 57,
      aggregates: {},
      qname: "Jobs",
      order_by: "-end_time",
      pagination: { page: 1, num_pages: 1 },
    };

    it("exposes nj, rows and row jids by test id once ready", async () => {
      setJobListQueryMock({ data: twoJobs });
      const view = renderJobList();
      await waitFor(() => expectSinglePageState(view.container, "ready"));
      expect(screen.getByTestId("job-list-total")).toHaveAttribute("data-nj", "57");
      expect(screen.getByTestId("job-list-total")).toHaveTextContent("Jobs = 57");
      const rows = within(screen.getByTestId("job-list-rows")).getAllByTestId("job-list-row");
      expect(rows).toHaveLength(2);
      expect(screen.getAllByTestId("job-row-jid").map((cell) => cell.textContent)).toEqual([
        "101",
        "102",
      ]);
      expect(screen.queryByTestId("job-list-empty")).not.toBeInTheDocument();
    });

    it("marks an empty list and its empty row", async () => {
      setJobListQueryMock({ data: { ...twoJobs, job_list: [], nj: 0 } });
      const view = renderJobList();
      await waitFor(() => expectSinglePageState(view.container, "empty"));
      expect(screen.getByTestId("job-list-empty")).toHaveTextContent(/no jobs match/i);
    });

    it.each([
      ["loading", { initialLoading: true }],
      ["loading", { tableBusy: true, data: twoJobs }],
      ["error", { error: "Job list failed" }],
    ] as const)("marks data-page-state=%s", (state, overrides) => {
      setJobListQueryMock(overrides as never);
      const view = renderJobList();
      expectSinglePageState(view.container, state);
    });
  });
});

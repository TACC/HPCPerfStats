import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PowerEfficiency from "../PowerEfficiency";
import { usePowerEfficiencySection } from "@/hooks/use-power-efficiency";
import type { PowerEfficiencySectionName } from "@/types/view-models";
import { axeSeriousViolations } from "@test/vitest/axe-test-utils";
import { expectSinglePageState } from "@test/vitest/test-utils/page-state";
import { renderWithProviders } from "@test/vitest/test-utils/render-with-providers";
import { POWER_EFFICIENCY_WIRE } from "@test/vitest/test-utils/power-efficiency-wire";

vi.mock("@/hooks/use-power-efficiency", () => ({
  usePowerEfficiencySection: vi.fn(),
}));

vi.mock("@/components/BokehPlotWithLimitation", () => ({
  default: ({ id, embedAriaLabel }: { id: string; embedAriaLabel?: string }) => (
    <div data-testid={id} role="img" aria-label={embedAriaLabel} />
  ),
}));

type HookState = ReturnType<typeof usePowerEfficiencySection>;

const IDLE: Omit<HookState, "data"> = {
  error: null,
  initialLoading: false,
  sectionBusy: false,
  refetch: vi.fn() as unknown as HookState["refetch"],
};

/** Per-section hook result; a section not listed returns its wire body when enabled. */
function mockSections(overrides: Partial<Record<PowerEfficiencySectionName, Partial<HookState>>> = {}) {
  vi.mocked(usePowerEfficiencySection).mockImplementation((section, { enabled }) => {
    const override = overrides[section];
    if (override) return { ...IDLE, data: null, ...override } as HookState;
    return {
      ...IDLE,
      data: enabled ? POWER_EFFICIENCY_WIRE[section] : null,
    } as HookState;
  });
}

const STAFF = { logged_in: true, username: "ops", is_staff: true };

function renderPage(session: Record<string, unknown> = STAFF) {
  return renderWithProviders(<PowerEfficiency />, { session });
}

function lastCallFor(section: PowerEfficiencySectionName) {
  const calls = vi.mocked(usePowerEfficiencySection).mock.calls.filter(([s]) => s === section);
  return calls[calls.length - 1]?.[1];
}

describe("PowerEfficiency", () => {
  beforeEach(() => {
    mockSections();
  });

  afterEach(() => {
    vi.mocked(usePowerEfficiencySection).mockReset();
  });

  it("shows a page-level loading state before the summary arrives", () => {
    mockSections({ summary: { initialLoading: true } });
    const { container } = renderPage();

    expect(
      screen.getByRole("heading", { level: 1, name: "Power Usage and Efficiency of Computation" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Loading window summary…")).toBeInTheDocument();
    expectSinglePageState(container, "loading");
  });

  it("renders summary cards, the window and the open energy section without scientific notation", async () => {
    const { container } = renderPage();

    const cards = screen.getByTestId("power-efficiency-summary-cards");
    expect(within(cards).getByText("Energy (kWh)").nextElementSibling).toHaveTextContent("5.60");
    expect(within(cards).getByText("Jobs").nextElementSibling).toHaveTextContent("3");
    expect(
      within(cards).getByText("Distinct hosts seen (lower bound of capacity)"),
    ).toBeInTheDocument();
    expect(screen.getByTestId("power-efficiency-window")).toHaveTextContent(
      /America\/Chicago.*one bucket per day \(chosen automatically\)/,
    );

    const energy = screen.getByTestId("power-efficiency-energy_efficiency-section");
    expect(energy).toHaveAttribute("data-section-state", "ready");
    expect(within(energy).getByTestId("power-efficiency-energy_efficiency-plot")).toBeInTheDocument();
    expect(
      within(energy).getByText(/estimated from GPU pipe duty cycles, not counted/, {
        selector: "li",
      }),
    ).toBeInTheDocument();
    const table = within(energy).getByTestId("power-efficiency-energy_efficiency-table");
    expect(
      within(table).getByRole("button", { name: /GPU GFLOP per Wh \(estimated\) \(GFLOP\/Wh\)/ }),
    ).toBeInTheDocument();
    expect(within(table).getByText("2026-12-05 (partial)")).toBeInTheDocument();
    expect(within(table).getByText("1,234,567.89")).toBeInTheDocument();
    expect(
      within(table).getByRole("button", {
        name: /Node GFLOP per Wh \(CPU \+ estimated GPU\) \(GFLOP\/Wh\)/,
      }),
    ).toBeInTheDocument();
    expect(within(table).getByText("850.25")).toBeInTheDocument();
    // Device energy behind the fleet GFLOP per Wh weighting.
    expect(within(table).getByRole("button", { name: /GPU energy \(kWh\)/ })).toBeInTheDocument();
    expect(within(table).getByText("1.75")).toBeInTheDocument();
    expect(within(table).getByText("0.00")).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/\d[eE][+-]?\d/);
    expect(table.querySelector("caption")).toHaveTextContent("Energy and efficiency per day");
    expectSinglePageState(container, "ready");
    expect(await axeSeriousViolations(container)).toEqual([]);
  });

  it("loads collapsed sections only when opened", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(lastCallFor("machine_use")?.enabled).toBe(false);
    const machine = screen.getByTestId("power-efficiency-machine_use-section");
    expect(machine).toHaveAttribute("data-section-state", "collapsed");

    await user.click(screen.getByRole("button", { name: "Machine use" }));

    expect(lastCallFor("machine_use")?.enabled).toBe(true);
    const table = await screen.findByTestId("power-efficiency-machine_use-table");
    expect(within(table).getByText("100.00% (capped; raw 112.50%)")).toBeInTheDocument();
    expect(
      within(machine).getAllByText(/capacity is a lower bound/).length,
    ).toBeGreaterThan(0);
  });

  it("decodes GPU clock event reasons and links top jobs to Job Detail", async () => {
    const user = userEvent.setup();
    const { container } = renderPage();

    await user.click(screen.getByRole("button", { name: "CPU and GPU indicators" }));

    const flags = await screen.findByTestId("power-efficiency-flag-table");
    expect(within(flags).getByText("SW power cap")).toBeInTheDocument();

    const top = screen.getByTestId("power-efficiency-top-jobs");
    expect(within(top).getByRole("link", { name: "pe-wire-1" })).toHaveAttribute(
      "href",
      expect.stringMatching(/^\/machine\/job\/pe-wire-1\/?$/),
    );
    expect(
      within(top).getByText("SW power cap, HW thermal slowdown (from the maximum reason value)"),
    ).toBeInTheDocument();
    // Module-power (GH200) jobs carry no CPU/GPU split; the node ratio shows.
    expect(
      within(top).getByRole("button", {
        name: /Node GFLOP per Wh \(CPU \+ estimated GPU\) \(GFLOP\/Wh\)/,
      }),
    ).toBeInTheDocument();
    expect(within(top).getByText("640.50")).toBeInTheDocument();
    expect(within(top).getByRole("button", { name: /CPU energy \(kWh\)/ })).toBeInTheDocument();

    const sentinelToggle = screen.getByRole("button", {
      name: /Monitor read-failure runs \(1 rows from 1 reporting hosts\)/,
    });
    expect(screen.queryByTestId("power-efficiency-sentinel-table")).not.toBeInTheDocument();
    await user.click(sentinelToggle);
    const sentinels = await screen.findByTestId("power-efficiency-sentinel-table");
    expect(within(sentinels).getByText("-2 NOT_PRESENT")).toBeInTheDocument();
    expect(await axeSeriousViolations(container)).toEqual([]);
  });

  it("sorts a table when a column header is activated", async () => {
    const user = userEvent.setup();
    renderPage();
    const table = screen.getByTestId("power-efficiency-energy_efficiency-table");
    const firstBucket = () =>
      within(table).getAllByTestId("power-efficiency-energy_efficiency-table-row")[0];
    expect(firstBucket()).toHaveTextContent("2026-12-05");

    await user.click(within(table).getByRole("button", { name: /^Sort by Energy \(kWh\)/ }));

    expect(firstBucket()).toHaveTextContent("2026-12-05");
    await user.click(within(table).getByRole("button", { name: /^Sort by Energy \(kWh\)/ }));
    expect(firstBucket()).toHaveTextContent("2026-12-06");
  });

  it("keeps other sections on screen when one section fails", () => {
    mockSections({ energy_efficiency: { error: "Section query failed; retry" } });
    const { container } = renderPage();

    const energy = screen.getByTestId("power-efficiency-energy_efficiency-section");
    expect(energy).toHaveAttribute("data-section-state", "error");
    expect(
      within(energy).getByText("Error loading Energy and efficiency: Section query failed; retry"),
    ).toBeInTheDocument();
    expect(screen.getByTestId("power-efficiency-summary-cards")).toBeInTheDocument();
    expectSinglePageState(container, "ready");
  });

  it("marks the page empty for a window without jobs and shows empty tables", async () => {
    const user = userEvent.setup();
    mockSections({
      summary: {
        data: {
          ...POWER_EFFICIENCY_WIRE.summary,
          totals: { ...POWER_EFFICIENCY_WIRE.summary.totals, jobs: 0, energy_kwh: null },
        },
      },
    });
    const { container } = renderPage();
    expectSinglePageState(container, "empty");
    expect(
      within(screen.getByTestId("power-efficiency-summary-cards"))
        .getByText("Energy (kWh)")
        .nextElementSibling,
    ).toHaveTextContent("N/A");

    await user.click(
      screen.getByRole("button", { name: "Computation mix (floating point and integer)" }),
    );
    const precision = screen.getByTestId("power-efficiency-precision-section");
    expect(within(precision).getByText("No chart: no jobs in this window.")).toBeInTheDocument();
    expect(within(precision).getByText("No buckets in this window.")).toBeInTheDocument();
  });

  it("shows the server error when the summary fails", () => {
    mockSections({ summary: { error: "Staff access required" } });
    const { container } = renderPage();
    expect(
      screen.getByText("Error loading the window summary: Staff access required"),
    ).toBeInTheDocument();
    expectSinglePageState(container, "error");
  });

  it("shows the staff-required error and fetches nothing for a non-staff session", async () => {
    const { container } = renderPage({ logged_in: true, username: "bob", is_staff: false });

    expect(screen.getByText(/Staff access required/)).toBeInTheDocument();
    expect(screen.queryByTestId("power-efficiency-summary-cards")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Machine use" })).not.toBeInTheDocument();
    expect(lastCallFor("summary")?.enabled).toBe(false);
    expectSinglePageState(container, "error");
    expect(await axeSeriousViolations(container)).toEqual([]);
  });

  it("validates the window and applies days and bucket to every section", async () => {
    const user = userEvent.setup();
    renderPage();
    const days = screen.getByLabelText("Window (days):");

    await user.clear(days);
    await user.type(days, "400");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Days must be a whole number between 1 and 365.")).toBeInTheDocument();
    expect(days).toHaveAttribute("aria-invalid", "true");
    expect(lastCallFor("summary")?.days).toBe(30);

    await user.clear(days);
    await user.type(days, "90");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(lastCallFor("summary")?.days).toBe(90));
    expect(lastCallFor("energy_efficiency")?.days).toBe(90);
    expect(
      screen.queryByText("Days must be a whole number between 1 and 365."),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("combobox", { name: "Bucket:" }));
    await user.click(await screen.findByRole("option", { name: "Calendar month" }));
    await waitFor(() => expect(lastCallFor("summary")?.bucket).toBe("month"));
    expect(lastCallFor("energy_efficiency")?.bucket).toBe("month");
  });

  it("dims a section during a refetch without blocking its controls", () => {
    mockSections({
      energy_efficiency: { data: POWER_EFFICIENCY_WIRE.energy_efficiency, sectionBusy: true },
    });
    renderPage();
    const energy = screen.getByTestId("power-efficiency-energy_efficiency-section");
    expect(energy).toHaveAttribute("data-section-state", "loading");
    const busy = energy.querySelector("[aria-busy='true']");
    expect(busy).not.toBeNull();
    expect(busy?.className).not.toMatch(/pointer-events-none/);
  });
});

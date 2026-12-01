import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { AdminMonitorDataQuality } from "@/api/generated/models/adminMonitorDataQuality";
import { axeSeriousViolations } from "@test/vitest/axe-test-utils";
import AdminMonitorDataQualityPanel, {
  dataQualitySectionTitle,
} from "./AdminMonitorDataQualityPanel";

const DATA_QUALITY: AdminMonitorDataQuality = {
  computed_at: "2026-11-30T15:00:00Z",
  checks: [
    {
      id: "Q1",
      value: 3.5,
      unit: "minutes",
      warn: 15,
      fail: 120,
      status: "ok",
      detail: "newest host_data sample at 2026-11-30T14:56:30+00:00",
    },
    {
      id: "Q2",
      value: 90.25,
      unit: "%",
      warn: 95,
      fail: 80,
      status: "warn",
      detail: "1805 of 2000 jobs have metrics",
    },
    {
      id: "Q3",
      value: 12,
      unit: "%",
      warn: 50,
      fail: 20,
      status: "fail",
      detail: "120 jobs vs weekday median 1000",
    },
    {
      id: "Q4",
      value: null,
      unit: "hours",
      warn: 6,
      fail: 26,
      status: "unknown",
      detail: "query failed",
    },
  ],
};

function row(id: string) {
  return screen.getByTestId(`data-quality-row-${id}`);
}

describe("AdminMonitorDataQualityPanel", () => {
  it("renders Q1-Q4 with value, unit, thresholds in the bad direction, status text and detail", async () => {
    const { container } = render(<AdminMonitorDataQualityPanel dataQuality={DATA_QUALITY} />);

    const q1 = within(row("Q1"));
    expect(q1.getByText("Q1")).toBeInTheDocument();
    expect(q1.getByText("Ingest freshness")).toBeInTheDocument();
    expect(q1.getByTestId("data-quality-value")).toHaveTextContent("3.5 minutes");
    expect(q1.getByTestId("data-quality-warn")).toHaveTextContent("≥ 15 minutes");
    expect(q1.getByTestId("data-quality-fail")).toHaveTextContent("≥ 120 minutes");
    expect(q1.getByTestId("data-quality-status")).toHaveTextContent("OK");
    expect(q1.getByText(/newest host_data sample/)).toBeInTheDocument();

    const q2 = within(row("Q2"));
    expect(q2.getByTestId("data-quality-value")).toHaveTextContent("90.25%");
    expect(q2.getByTestId("data-quality-warn")).toHaveTextContent("≤ 95%");
    expect(q2.getByTestId("data-quality-fail")).toHaveTextContent("≤ 80%");
    expect(q2.getByTestId("data-quality-status")).toHaveTextContent("Warning");

    expect(within(row("Q3")).getByTestId("data-quality-status")).toHaveTextContent("Failing");

    const q4 = within(row("Q4"));
    expect(q4.getByTestId("data-quality-value")).toHaveTextContent("—");
    expect(q4.getByTestId("data-quality-status")).toHaveTextContent("Unknown");

    for (const [id, status] of [
      ["Q1", "ok"],
      ["Q2", "warn"],
      ["Q3", "fail"],
      ["Q4", "unknown"],
    ]) {
      expect(row(id)).toHaveAttribute("data-status", status);
    }
    expect(screen.getByText(/Computed at/)).toBeInTheDocument();
    expect(await axeSeriousViolations(container)).toEqual([]);
  });

  it("shows an empty message when no checks are returned", () => {
    render(
      <AdminMonitorDataQualityPanel dataQuality={{ checks: [], computed_at: "2026-11-30T15:00:00Z" }} />,
    );
    expect(screen.getByText("No data-quality checks returned.")).toBeInTheDocument();
  });

  it("summarizes status counts in the section title", () => {
    expect(dataQualitySectionTitle(null)).toBe("Data quality (Q1-Q4)");
    expect(dataQualitySectionTitle(DATA_QUALITY)).toBe(
      "Data quality (Q1-Q4) — 1 failing, 1 warning, 1 unknown",
    );
    expect(
      dataQualitySectionTitle({ ...DATA_QUALITY, checks: [DATA_QUALITY.checks[0]] }),
    ).toBe("Data quality (Q1-Q4) — all OK");
  });
});

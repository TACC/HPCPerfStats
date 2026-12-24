import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { AdminMonitorArchiveSpace } from "@/api/generated/models/adminMonitorArchiveSpace";
import { axeSeriousViolations } from "@test/vitest/axe-test-utils";
import AdminMonitorArchiveSpaceAlert from "./AdminMonitorArchiveSpaceAlert";

const SPACE: AdminMonitorArchiveSpace = {
  version: 1,
  at: 1798000000,
  free_bytes: 2.25e12,
  free_rate: -1.5e6,
  reclaim_per_h: null,
  node_spool_s: 172800,
  node_spool_reported: false,
  blocked_since: null,
  loss_s: 36000,
  sealed_full_days: 12.5,
  alerts: ["archive_data_loss_near", "sealed_archive_full"],
};

describe("AdminMonitorArchiveSpaceAlert", () => {
  it("states when samples are lost, when sealed days fill the disk and the free space", async () => {
    const { container } = render(<AdminMonitorArchiveSpaceAlert space={SPACE} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Samples will be lost in about 10 hours");
    expect(alert).toHaveTextContent("an assumed node spool time");
    expect(alert).toHaveTextContent("in about 12.5 days");
    expect(alert).toHaveTextContent("Free now: 2.3 TB");
    expect(await axeSeriousViolations(container)).toEqual([]);
  });

  it("names only the alert that holds", () => {
    render(
      <AdminMonitorArchiveSpaceAlert
        space={{ ...SPACE, alerts: ["archive_data_loss_near"], node_spool_reported: true }}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("the spool time nodes report");
    expect(alert).not.toHaveTextContent("Sealed days");
  });

  it("renders nothing without a forecast or without an alert", () => {
    const { container, rerender } = render(<AdminMonitorArchiveSpaceAlert space={null} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<AdminMonitorArchiveSpaceAlert space={{ ...SPACE, alerts: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });
});

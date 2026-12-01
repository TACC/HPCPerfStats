import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PageNotFound from "../PageNotFound";
import { expectSinglePageState } from "@test/vitest/test-utils/page-state";

describe("PageNotFound", () => {
  it("shows a not-found alert with a link back to browse jobs", () => {
    render(
      <>
        <PageNotFound />
      </>,
    );

    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /page not found/i })).toBeInTheDocument();
    expect(
      screen.getByText(/that address is not part of hpcperfstats/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /browse jobs/i })).toHaveAttribute(
      "href",
      "/machine",
    );
  });

  it("marks the view root ready so the harness can read the h1", () => {
    const { container } = render(<PageNotFound />);
    expectSinglePageState(container, "ready");
  });
});

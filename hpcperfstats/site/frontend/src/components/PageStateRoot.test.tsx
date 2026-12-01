import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PageStateRoot from "./PageStateRoot";

describe("PageStateRoot", () => {
  it("renders one element carrying data-page-state and passes through attributes", () => {
    const { container } = render(
      <PageStateRoot state="ready" className="pb-6" aria-busy={false}>
        <h1>Title</h1>
      </PageStateRoot>,
    );
    const roots = container.querySelectorAll("[data-page-state]");
    expect(roots).toHaveLength(1);
    expect(roots[0]).toHaveAttribute("data-page-state", "ready");
    expect(roots[0]).toHaveClass("pb-6");
    expect(roots[0]).toHaveAttribute("aria-busy", "false");
    expect(screen.getByRole("heading", { name: "Title" })).toBeInTheDocument();
  });
});

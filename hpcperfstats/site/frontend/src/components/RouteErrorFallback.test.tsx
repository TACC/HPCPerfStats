import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useClientErrorBeacon } from "@/hooks/use-client-error-beacon";
import { requestIdForError } from "@/utils/request-id";
import { axeSeriousViolations } from "@test/vitest/axe-test-utils";
import { expectSinglePageState } from "@test/vitest/test-utils/page-state";
import RouteErrorFallback from "./RouteErrorFallback";

vi.mock("@/hooks/use-client-error-beacon", () => ({
  useClientErrorBeacon: vi.fn(),
}));

vi.mock("@/utils/request-id", () => ({
  requestIdForError: vi.fn(),
}));

function renderFallback(error: Error, reset = vi.fn()) {
  const view = render(
    <RouteErrorFallback
      error={error}
      reset={reset}
      heading="Page error"
      fallbackMessage="Something went wrong loading this page."
    />,
  );
  return { ...view, reset };
}

describe("RouteErrorFallback", () => {
  afterEach(() => {
    vi.mocked(useClientErrorBeacon).mockReset();
    vi.mocked(requestIdForError).mockReset();
  });

  it("shows the heading, failure line, message and request id in an error page state", async () => {
    vi.mocked(requestIdForError).mockReturnValue("4f2c9a");
    const error = new Error("Cannot read properties of undefined");
    const { container } = renderFallback(error);

    expectSinglePageState(container, "error");
    expect(container.querySelector("main")).toBeNull();
    expect(screen.getByRole("heading", { level: 1, name: "Page error" })).toBeInTheDocument();
    expect(screen.getByText("This page failed to load.")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Cannot read properties of undefined");
    expect(screen.getByTestId("error-request-id")).toHaveTextContent("4f2c9a");
    expect(useClientErrorBeacon).toHaveBeenCalledWith(error, "4f2c9a");
    expect(await axeSeriousViolations(container)).toEqual([]);
  });

  it("omits the request id line when none is known and uses the fallback message", () => {
    vi.mocked(requestIdForError).mockReturnValue(null);
    renderFallback(new Error(""));
    expect(screen.queryByTestId("error-request-id")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Something went wrong loading this page.");
    expect(useClientErrorBeacon).toHaveBeenCalledWith(expect.any(Error), null);
  });

  it("calls reset from Try again", async () => {
    vi.mocked(requestIdForError).mockReturnValue(null);
    const { reset } = renderFallback(new Error("boom"));
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(reset).toHaveBeenCalledTimes(1);
  });
});

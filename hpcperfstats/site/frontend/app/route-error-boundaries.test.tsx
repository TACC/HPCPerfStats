import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { clientErrorCreate } from "@/api/generated/session/session";
import MachineError from "./machine/error";
import PubError from "./pub/error";

vi.mock("@/api/generated/session/session", () => ({
  clientErrorCreate: vi.fn(() => Promise.resolve({ status: 204 })),
}));

describe("route error boundaries", () => {
  afterEach(() => {
    vi.mocked(clientErrorCreate).mockClear();
  });

  it.each([
    ["machine", MachineError, "Page error", "Something went wrong loading this page."],
    ["pub", PubError, "Dashboard error", "Something went wrong loading this public page."],
  ])("%s boundary renders the failure page and posts one beacon", async (name, Boundary, h1, fallback) => {
    // Distinct digests: the beacon dedupes by error identity within one page load.
    render(<Boundary error={Object.assign(new Error(""), { digest: name })} reset={vi.fn()} />);
    expect(screen.getByRole("heading", { level: 1, name: h1 })).toBeInTheDocument();
    expect(screen.getByText("This page failed to load.")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(fallback);
    expect(document.querySelector('[data-page-state="error"]')).not.toBeNull();
    await waitFor(() => expect(clientErrorCreate).toHaveBeenCalledTimes(1));
    expect(vi.mocked(clientErrorCreate).mock.calls[0][0]).toMatchObject({
      digest: name,
      path: window.location.pathname,
    });
  });
});

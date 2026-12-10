import { useState, type MouseEvent } from "react";
import { screen, waitFor, act, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { axeSeriousViolations } from "@test/vitest/axe-test-utils";
import Layout from "./Layout";
import { getSessionRetrieveQueryKey } from "@/api/generated/session/session";
import { orvalOkEnvelope } from "@test/vitest/test-utils/orval-envelope";
import {
  createTestQueryClient,
  renderWithProviders,
} from "@test/vitest/test-utils/render-with-providers";
import { nextNavigationMock } from "@test/vitest/test-utils/next-navigation-state";

const mutateAsync = vi.fn();
const invalidateMutateAsync = vi.fn();

vi.mock("./hooks/use-home-options", () => ({
  useHomeOptions: vi.fn(() => ({
    options: {
      metrics: [],
      queues: ["normal", "development"],
      states: ["COMPLETED", "FAILED"],
    },
    error: null,
    loading: false,
  })),
}));

vi.mock("@/api/generated/session/session", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/generated/session/session")>();
  return {
    ...actual,
    useSessionDropStaffCreate: () => ({
      mutateAsync,
      isPending: false,
    }),
  };
});

vi.mock("@/api/generated/admin/admin", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/generated/admin/admin")>();
  return {
    ...actual,
    useCacheInvalidatePageCreate: () => ({
      mutateAsync: invalidateMutateAsync,
      isPending: false,
    }),
  };
});

const { siteIdentityMock } = vi.hoisted(() => ({
  siteIdentityMock: {
    SITE_MACHINE_NAME: "Fractal",
    SITE_GIT_COMMIT: "abcdef1234567890abcdef1234567890abcdef12",
    SITE_GIT_VERSION_TAG: "2.4",
    SITE_GIT_COMMITS_SINCE_TAG: 1204,
    SITE_CODE_VERSION: "3.1",
  },
}));

vi.mock("@/config/site-identity", () => ({
  get SITE_MACHINE_NAME() {
    return siteIdentityMock.SITE_MACHINE_NAME;
  },
  get SITE_GIT_COMMIT() {
    return siteIdentityMock.SITE_GIT_COMMIT;
  },
  get SITE_GIT_VERSION_TAG() {
    return siteIdentityMock.SITE_GIT_VERSION_TAG;
  },
  get SITE_GIT_COMMITS_SINCE_TAG() {
    return siteIdentityMock.SITE_GIT_COMMITS_SINCE_TAG;
  },
  get SITE_CODE_VERSION() {
    return siteIdentityMock.SITE_CODE_VERSION;
  },
}));

function renderLayout(session, onSessionChange = vi.fn(), children = <div>Child content</div>) {
  return renderWithProviders(
    <Layout session={session} onSessionChange={onSessionChange}>
      {children}
    </Layout>,
  );
}

function SessionHarness() {
  const [session, setSession] = useState({
    logged_in: true,
    username: "alice",
    is_staff: true,
  });

  return (
    <Layout session={session} onSessionChange={setSession}>
      <div>Child content</div>
    </Layout>
  );
}

describe("Layout", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    mutateAsync.mockReset();
    invalidateMutateAsync.mockReset();
  });

  it("shows staff actions menu only for staff sessions", async () => {
    const user = userEvent.setup();
    const firstRender = renderLayout({
      logged_in: true,
      username: "alice",
      is_staff: true,
    });
    await user.click(screen.getByRole("button", { name: "Staff actions" }));
    expect(await screen.findByText("HPCPerfStats Monitor")).toBeInTheDocument();
    firstRender.unmount();

    renderLayout({ logged_in: true, username: "bob", is_staff: false });
    expect(
      screen.queryByRole("button", { name: "Staff actions" }),
    ).not.toBeInTheDocument();
  });

  it("shows staff menu items including GitHub commit link", async () => {
    const user = userEvent.setup();
    renderLayout({
      logged_in: true,
      username: "alice",
      is_staff: true,
    });
    await user.click(screen.getByRole("button", { name: "Staff actions" }));
    const items = await screen.findAllByRole("menuitem");
    expect(items).toHaveLength(6);
    expect(items.map((item) => item.textContent?.trim())).toEqual([
      "Job Failure Monitor",
      "Power Usage and Efficiency of Computation",
      "HPCPerfStats Monitor",
      "Disable Staff Permissions",
      "Invalidate Cache For Page",
      "Current github commit: abcdef1",
    ]);
    expect(screen.queryByText("Create test user")).not.toBeInTheDocument();
    const commitLink = screen.getByRole("menuitem", {
      name: "Current github commit: abcdef1",
    });
    expect(commitLink).toHaveAttribute(
      "href",
      "https://github.com/TACC/HPCPerfStats/tree/abcdef1234567890abcdef1234567890abcdef12",
    );
    expect(commitLink).toHaveAttribute("target", "_blank");
    expect(commitLink).toHaveAttribute("rel", "noopener noreferrer");
    expect(
      screen.getAllByTestId("staff-build-line").map((el) => el.textContent),
    ).toEqual(["Version 2.4 +1204 commits", "3.1 candidate"]);
    expect(screen.getByRole("group", { name: /Version 2\.4 \+1204 commits/ })).toContainElement(
      commitLink,
    );
    for (const item of items) {
      expect(item).toBeVisible();
    }
  });

  it("points Logout at the Django session-flush URL, not the SPA prefix", () => {
    renderLayout({
      logged_in: true,
      username: "alice",
      is_staff: false,
    });
    const logoutLinks = screen.getAllByRole("link", { name: "Logout" });
    expect(logoutLinks.length).toBeGreaterThan(0);
    for (const link of logoutLinks) {
      expect(link).toHaveAttribute("href", "/logout/");
    }
  });

  it("shows Create test user only when the session advertises separate_test_login", async () => {
    const user = userEvent.setup();
    renderLayout({
      logged_in: true,
      username: "alice",
      is_staff: true,
      separate_test_login: true,
    });
    await user.click(screen.getByRole("button", { name: "Staff actions" }));
    const items = await screen.findAllByRole("menuitem");
    expect(items.map((item) => item.textContent?.trim())).toContain(
      "Create test user",
    );
  });

  it("routes the staff Power Usage and Efficiency item to its page", async () => {
    const user = userEvent.setup();
    renderLayout({ logged_in: true, username: "alice", is_staff: true });
    await user.click(screen.getByRole("button", { name: "Staff actions" }));
    await user.click(
      await screen.findByRole("menuitem", { name: "Power Usage and Efficiency of Computation" }),
    );
    expect(nextNavigationMock.router.push).toHaveBeenCalledWith("/machine/power_efficiency/");
  });

  it("shows Power Usage and Efficiency in the mobile staff tools for staff only", async () => {
    const user = userEvent.setup();
    const staffRender = renderLayout({ logged_in: true, username: "alice", is_staff: true });
    await user.click(screen.getByRole("button", { name: "Account and tools" }));
    const tools = screen.getByRole("group", { name: "Account and staff tools" });
    const link = within(tools).getByRole("link", {
      name: "Power Usage and Efficiency of Computation",
    });
    expect(link.getAttribute("href")).toMatch(/^\/machine\/power_efficiency\/?$/);
    const labels = within(tools)
      .getAllByRole("link")
      .map((el) => el.textContent?.trim());
    expect(labels.indexOf("Power Usage and Efficiency of Computation")).toBe(
      labels.indexOf("Job Failure Monitor") + 1,
    );
    staffRender.unmount();

    renderLayout({ logged_in: true, username: "bob", is_staff: false });
    await user.click(screen.getByRole("button", { name: "Account and tools" }));
    expect(
      screen.queryByText("Power Usage and Efficiency of Computation"),
    ).not.toBeInTheDocument();
  });

  it("shows commit link in mobile staff section", async () => {
    const user = userEvent.setup();
    renderLayout({
      logged_in: true,
      username: "alice",
      is_staff: true,
    });
    await user.click(screen.getByRole("button", { name: "Account and tools" }));
    const commitLink = screen.getByRole("link", {
      name: "Current github commit: abcdef1",
    });
    expect(commitLink).toHaveAttribute(
      "href",
      "https://github.com/TACC/HPCPerfStats/tree/abcdef1234567890abcdef1234567890abcdef12",
    );
  });

  it("shows version and candidate lines under the mobile commit link", async () => {
    const user = userEvent.setup();
    renderLayout({ logged_in: true, username: "alice", is_staff: true });
    await user.click(screen.getByRole("button", { name: "Account and tools" }));
    expect(
      screen.getAllByTestId("staff-build-line-mobile").map((el) => el.textContent),
    ).toEqual(["Version 2.4 +1204 commits", "3.1 candidate"]);
  });

  it("shows only the version when the code version equals the tag", async () => {
    siteIdentityMock.SITE_CODE_VERSION = "2.4";
    const user = userEvent.setup();
    try {
      renderLayout({ logged_in: true, username: "alice", is_staff: true });
      await user.click(screen.getByRole("button", { name: "Staff actions" }));
      await screen.findAllByRole("menuitem");
      expect(
        screen.getAllByTestId("staff-build-line").map((el) => el.textContent),
      ).toEqual(["Version 2.4"]);
      expect(screen.queryByText(/candidate|commits/)).toBeNull();
    } finally {
      siteIdentityMock.SITE_CODE_VERSION = "3.1";
    }
  });

  it("hides the version lines when no version tag was baked", async () => {
    siteIdentityMock.SITE_GIT_VERSION_TAG = "";
    const user = userEvent.setup();
    try {
      renderLayout({ logged_in: true, username: "alice", is_staff: true });
      await user.click(screen.getByRole("button", { name: "Staff actions" }));
      expect(
        await screen.findByRole("menuitem", { name: "Current github commit: abcdef1" }),
      ).toBeInTheDocument();
      expect(screen.queryByTestId("staff-build-line")).toBeNull();
    } finally {
      siteIdentityMock.SITE_GIT_VERSION_TAG = "2.4";
    }
  });

  it("hides staff commit link when SITE_GIT_COMMIT is unset", async () => {
    siteIdentityMock.SITE_GIT_COMMIT = "";
    const user = userEvent.setup();
    try {
      renderLayout({
        logged_in: true,
        username: "alice",
        is_staff: true,
      });
      await user.click(screen.getByRole("button", { name: "Staff actions" }));
      const items = await screen.findAllByRole("menuitem");
      expect(items).toHaveLength(5);
      expect(screen.queryByRole("menuitem", { name: /Current github commit:/ })).toBeNull();
      expect(screen.queryByRole("menuitem", { name: "abcdef1" })).toBeNull();
    } finally {
      siteIdentityMock.SITE_GIT_COMMIT =
        "abcdef1234567890abcdef1234567890abcdef12";
    }
  });

  it("demotes staff session and displays login notice", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    mutateAsync.mockResolvedValue({
      ok: true,
      message:
        "Staff access removed for this session. Log out and log back in to restore staff access.",
      is_staff: false,
    });

    const queryClient = createTestQueryClient();
    const fetchQuerySpy = vi.spyOn(queryClient, "fetchQuery").mockResolvedValue(
      orvalOkEnvelope({
        logged_in: true,
        username: "alice",
        is_staff: false,
      }),
    );

    const user = userEvent.setup();
    renderWithProviders(<SessionHarness />, { queryClient });

    await user.click(screen.getByRole("button", { name: "Staff actions" }));
    await user.click(await screen.findByText("Disable Staff Permissions"));

    expect(mutateAsync).toHaveBeenCalledTimes(1);
    expect(fetchQuerySpy).toHaveBeenCalledWith(
      expect.objectContaining({ queryKey: getSessionRetrieveQueryKey() }),
    );
    expect(
      await screen.findByText(
        "Staff access removed for this session. Log out and log back in to restore staff access.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Staff actions" }),
    ).not.toBeInTheDocument();
  });

  it("does not render a skip link to main content", async () => {
    const view = renderLayout({ logged_in: true, username: "alice", is_staff: false });
    expect(
      screen.queryByRole("link", { name: /skip to main content/i }),
    ).not.toBeInTheDocument();
    expect(await axeSeriousViolations(view.container)).toEqual([]);
  });

  it("links to API key management page", () => {
    renderLayout({ logged_in: true, username: "alice", is_staff: false });
    expect(screen.getByRole("link", { name: "API key" })).toHaveAttribute("href", "/machine/api-key");
  });

  it("has no serious axe violations with extended search open", async () => {
    const user = userEvent.setup();
    const view = renderLayout({ logged_in: true, username: "alice", is_staff: false });
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();
    const backdrop = screen.getByTestId("extended-search-backdrop");
    expect(backdrop).toHaveClass("overflow-y-auto");
    expect(document.querySelector('[data-slot="dialog"]')).toBeNull();
    expect(await axeSeriousViolations(view.container)).toEqual([]);
  });

  it("links header home controls to /machine/ not site root", () => {
    renderLayout({ logged_in: true, username: "alice", is_staff: false });
    const homeLinks = screen.getAllByRole("link", { name: /hpcperfstats/i });
    expect(homeLinks.length).toBeGreaterThan(0);
    for (const link of homeLinks) {
      const href = link.getAttribute("href");
      expect(href).toMatch(/^\/machine\/?$/);
      expect(href).not.toBe("/");
    }
  });

  it("closes extended search on Escape and restores focus to toggle", async () => {
    const user = userEvent.setup();
    renderLayout({ logged_in: true, username: "alice", is_staff: false });
    const toggle = screen.getByRole("button", { name: /extended search/i });
    await user.click(toggle);
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    await user.keyboard("{Escape}");

    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: /extended search/i })).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(toggle).toHaveFocus();
    });
  });

  it("closes extended search when main content outside the panel is clicked", async () => {
    const user = userEvent.setup();
    renderLayout({ logged_in: true, username: "alice", is_staff: false });
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    await user.click(screen.getByText("Child content"));

    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: /extended search/i })).not.toBeInTheDocument();
    });
  });

  it("keeps extended search open when a queue option in the portaled select is chosen", async () => {
    const user = userEvent.setup();
    renderLayout({ logged_in: true, username: "alice", is_staff: false });
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    const queueTrigger = await screen.findByRole("combobox", { name: /^queue/i });
    await user.click(queueTrigger);
    const option = await screen.findByRole("option", { name: "normal" });
    await user.click(option);

    expect(screen.getByRole("dialog", { name: /extended search/i })).toBeInTheDocument();
    expect(queueTrigger).toHaveTextContent("normal");
  });

  it("keeps extended search open when help popover content is clicked", async () => {
    const user = userEvent.setup();
    renderLayout({ logged_in: true, username: "alice", is_staff: false });
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    const helpButtons = await screen.findAllByRole("button", { name: /^help:/i });
    expect(helpButtons.length).toBeGreaterThan(0);
    await user.click(helpButtons[0]);
    const popoverContent = await screen.findByTestId("variable-info-tooltip");
    expect(popoverContent.closest('[data-slot="popover-content"]')).not.toBeNull();
    await user.click(popoverContent);

    expect(screen.getByRole("dialog", { name: /extended search/i })).toBeInTheDocument();
  });

  it("keeps extended search open when pointerdown hits a portaled select-content root", async () => {
    const user = userEvent.setup();
    renderLayout({ logged_in: true, username: "alice", is_staff: false });
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    const portal = document.createElement("div");
    portal.setAttribute("data-slot", "select-content");
    const option = document.createElement("div");
    option.setAttribute("role", "option");
    option.textContent = "synthetic-queue";
    portal.appendChild(option);
    document.body.appendChild(portal);

    option.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true }));

    expect(screen.getByRole("dialog", { name: /extended search/i })).toBeInTheDocument();
    portal.remove();
  });

  it("keeps main content links clickable while extended search is open", async () => {
    const user = userEvent.setup();
    const onJobLinkClick = vi.fn((e: MouseEvent) => e.preventDefault());
    renderLayout(
      { logged_in: true, username: "alice", is_staff: false },
      vi.fn(),
      <a href="/machine/job/12345/" onClick={onJobLinkClick}>
        Job 12345
      </a>,
    );
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "Job 12345" }));

    expect(onJobLinkClick).toHaveBeenCalledTimes(1);
  });

  it("closes extended search when pathname changes", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <Layout session={{ logged_in: true, username: "alice", is_staff: false }}>
        <div>Child content</div>
      </Layout>,
      { withNavigationSync: true, initialPath: "/machine/jobs/" },
    );
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    await act(async () => {
      await nextNavigationMock.router.push("/machine/");
    });

    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: /extended search/i })).not.toBeInTheDocument();
    });
  });

  it("closes extended search when searchParams change on the same pathname", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <Layout session={{ logged_in: true, username: "alice", is_staff: false }}>
        <div>Child content</div>
      </Layout>,
      {
        withNavigationSync: true,
        initialPath: "/machine/jobs/?order_by=-end_time",
      },
    );
    await user.click(screen.getByRole("button", { name: /extended search/i }));
    expect(await screen.findByRole("dialog", { name: /extended search/i })).toBeInTheDocument();

    await act(async () => {
      await nextNavigationMock.router.push("/machine/jobs/?order_by=username");
    });

    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: /extended search/i })).not.toBeInTheDocument();
    });
  });

  it("shows build-time cluster name when session machine_name is empty", () => {
    renderLayout({
      logged_in: true,
      username: "alice",
      is_staff: false,
      machine_name: "",
    });
    expect(screen.getByText("Fractal")).toBeInTheDocument();
  });

  it("prefers session machine_name over build-time identity", () => {
    renderLayout({
      logged_in: true,
      username: "alice",
      is_staff: false,
      machine_name: "Live Cluster",
    });
    expect(screen.getByText("Live Cluster")).toBeInTheDocument();
    expect(screen.queryByText("Fractal")).not.toBeInTheDocument();
  });

  it("hides staff actions while placeholder session has is_staff false", () => {
    renderLayout({
      logged_in: true,
      username: "",
      is_staff: false,
      machine_name: "",
    });
    expect(screen.queryByRole("button", { name: "Staff actions" })).not.toBeInTheDocument();
  });
});

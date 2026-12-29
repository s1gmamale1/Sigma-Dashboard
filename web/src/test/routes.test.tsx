import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { PRIMARY_NAV_ITEMS, PendingSection } from "../app/AppShell";
import { appRoutes } from "../app/router";
import { THEME_STORAGE_KEY, ThemeProvider } from "../app/theme";
import { AuthProvider } from "../lib/auth";
import { serverAreas } from "./serverFixtures";

/**
 * The shell makes no network calls. The only Request built in these tests is
 * the one the data router constructs for each navigation, and Node's undici
 * Request rejects jsdom's AbortSignal as coming from a foreign realm — which
 * would break every click-through assertion. A plain stand-in keeps real
 * AbortController semantics while letting navigation through.
 */
class RouterRequest {
  readonly url: string;
  readonly method: string;
  readonly signal?: AbortSignal;

  constructor(
    input: string | URL,
    init: { method?: string; signal?: AbortSignal } = {},
  ) {
    this.url = String(input);
    this.method = init.method ?? "GET";
    this.signal = init.signal;
  }
}

vi.stubGlobal("Request", RouterRequest);

function renderRoute(path: string) {
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <RouterProvider router={router} />
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

/** Every route in the shell, plus the /login placeholder. */
const ROUTE_HEADINGS: Array<[string, string]> = [
  ["/", "Home"],
  ["/projects", "Projects"],
  // The workspace shell titles itself from the project the server returns; this
  // stub answers every path with the session payload, so there is no name and
  // the heading is the neutral one.
  ["/projects/12", "Project"],
  ["/reviews", "Reviews"],
  ["/team", "Team"],
  ["/admin", "Admin"],
  ["/login", "Sign in to Sigma"],
];

/** The routes that will one day hold data, and today must hold none. */
const DATA_ROUTES = ["/", "/projects", "/projects/12", "/reviews", "/team", "/admin"];

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  // Route rendering tests run as a signed-in admin; the guard itself is
  // covered in guard.test.tsx.
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            data: { username: "synth_admin", display_name: "Synthetic Admin", role: "admin", must_change_password: false, areas: serverAreas("admin") },
            meta: {},
            error: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    ),
  );
});

describe("routes", () => {
  it.each(ROUTE_HEADINGS)("%s renders the %s heading", async (path, heading) => {
    if (path === "/login") {
      // Signed out: /login shows the form (signed in, it redirects to Home).
      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(() =>
          Promise.resolve(
            new Response(JSON.stringify({ detail: "Not authenticated" }), {
              status: 401,
              headers: { "Content-Type": "application/json" },
            }),
          ),
        ),
      );
    }
    renderRoute(path);
    await screen.findByRole("heading", { level: 1 });
    expect(
      await screen.findByRole("heading", { level: 1, name: heading }),
    ).toBeInTheDocument();
  });

  it("marks the current primary destination", async () => {
    renderRoute("/team");
    await screen.findByRole("heading", { level: 1 });
    const primary = screen.getByRole("navigation", { name: "Primary" });
    expect(within(primary).getByRole("link", { name: "Team" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(primary).getByRole("link", { name: "Home" })).not.toHaveAttribute(
      "aria-current",
    );
  });

  // Replaces the old "open the preview record" click-through: the portfolio no
  // longer carries a fixed preview link into a project that does not exist.
  it("renders the workspace sub-nav for a usable project id", async () => {
    renderRoute("/projects/12");
    await screen.findByRole("heading", { level: 1 });
    const tabs = screen.getByRole("navigation", { name: "Project sections" });
    // Documents joined the rail in W6 (plan §5.3); this list used to stop at
    // "Activity" and assert the tab's absence, true only while the documents
    // API was Spec-only.
    for (const label of ["Overview", "Work", "Milestones", "Documents", "Activity"]) {
      expect(within(tabs).getByRole("link", { name: label })).toBeInTheDocument();
    }
  });

  it("answers an unusable project id with the generic not-found, asking nothing", async () => {
    renderRoute("/projects/demo");
    expect(
      await screen.findByRole("heading", { level: 1, name: "Page not found" }),
    ).toBeInTheDocument();
    const asked = (globalThis.fetch as unknown as { mock: { calls: unknown[][] } }).mock.calls
      .map((call) => String(call[0]));
    expect(asked.some((url) => url.includes("/projects/demo"))).toBe(false);
  });
});

describe("user menu", () => {
  it("keeps the primary rail to the four destinations", async () => {
    renderRoute("/");
    await screen.findByRole("heading", { level: 1 });
    const primary = screen.getByRole("navigation", { name: "Primary" });
    expect(
      within(primary)
        .getAllByRole("link")
        .map((link) => link.textContent),
    ).toEqual(PRIMARY_NAV_ITEMS.map((item) => item.label));
    expect(within(primary).queryByRole("link", { name: "Admin" })).toBeNull();
  });

  // The session payload carries a server areas map, so the menu points at the
  // W3 Administration page; "/admin" stays reachable as a route of its own.
  it("holds Administration, the theme switch and Sign out", async () => {
    renderRoute("/");
    await screen.findByRole("heading", { level: 1 });
    const trigger = screen.getByRole("button", { name: /synthetic admin/i });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("menu")).toBeNull();

    await userEvent.click(trigger);

    expect(trigger).toHaveAttribute("aria-expanded", "true");
    const menu = screen.getByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: "Administration" })).toHaveAttribute(
      "href",
      "/administration",
    );
    expect(
      within(menu).getByRole("menuitem", { name: /switch to .* theme/i }),
    ).toBeInTheDocument();
    expect(
      within(menu).getByRole("menuitem", { name: /sign out/i }),
    ).toBeInTheDocument();
  });

  it("closes on Escape and gives focus back to the trigger", async () => {
    renderRoute("/");
    await screen.findByRole("heading", { level: 1 });
    const trigger = screen.getByRole("button", { name: /synthetic admin/i });
    await userEvent.click(trigger);
    expect(screen.getByRole("menu")).toBeInTheDocument();

    await userEvent.keyboard("{Escape}");

    expect(screen.queryByRole("menu")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it("navigates to Administration from the menu", async () => {
    renderRoute("/");
    await screen.findByRole("heading", { level: 1 });
    await userEvent.click(screen.getByRole("button", { name: /synthetic admin/i }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Administration" }));
    expect(
      await screen.findByRole("heading", { level: 1, name: "Administration" }),
    ).toBeInTheDocument();
  });
});

describe("MOCKED status", () => {
  /**
   * The shell's global MOCKED strip is gone (W5 stage 4). It was a standing
   * claim about every screen, written when projects and reviews were
   * placeholders; they are real reads now, so on a signed-in page it labelled
   * live records as mocked. What is still waiting on an API says so where it
   * is, which is what the next case asserts.
   */
  it.each(DATA_ROUTES)("labels no live page as mocked on %s", async (path) => {
    renderRoute(path);
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByTestId("mock-strip")).toBeNull();
  });

  it("labels each pending section on screen", async () => {
    renderRoute("/team");
    await screen.findByRole("heading", { level: 1 });
    // Every section that waits on an API carries its own chip, not just the
    // page-level strip.
    expect(screen.getAllByText("MOCKED").length).toBeGreaterThan(1);
  });
});

describe("empty states", () => {
  it.each(DATA_ROUTES)("invents no rows or figures on %s", async (path) => {
    const { container } = renderRoute(path);
    await screen.findByRole("heading", { level: 1 });

    expect(container.querySelectorAll("table")).toHaveLength(0);
    expect(screen.queryAllByRole("row")).toHaveLength(0);
    expect(screen.queryAllByRole("listitem")).toHaveLength(0);

    const text = container.textContent ?? "";
    // "3 of 5 checked in", "43%" — the shapes an attendance, progress or
    // acceptance figure would take if anything here were invented.
    expect(text).not.toMatch(/\d+\s*of\s*\d+/);
    expect(text).not.toMatch(/\d+\s*%/);
    // And no progress meter fill, which is the same lie drawn instead of typed.
    expect(container.querySelectorAll(".track")).toHaveLength(0);
  });

  it("says why a pending section is empty", async () => {
    // The projects and reviews routes used to be the last PendingSection
    // screens; they are real reads now, so the shared wording is asserted on
    // the component itself rather than through a route that no longer uses it.
    render(<PendingSection overline="Portfolio" title="All projects" waits="the W4 delivery API" />);
    expect(screen.getByText(/stays empty until the W4 delivery API/)).toBeInTheDocument();
    expect(screen.getByText("Nothing to show yet")).toBeInTheDocument();
  });

  it("says why the Team roster is empty", async () => {
    renderRoute("/team");
    await screen.findByRole("heading", { level: 1 });
    expect(
      screen.getByText(/No roster data yet — awaits the W2 attendance API/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/No sample names, check-in times or chase counts/),
    ).toBeInTheDocument();
  });

  // Replaces the split queue/detail placeholder: the queue is a real read now,
  // and the only thing it may say with no rows is that nothing is waiting.
  it("keeps the reviews queue honestly empty", async () => {
    renderRoute("/reviews");
    await screen.findByRole("heading", { level: 1, name: "Reviews" });
    expect(screen.queryByText("No items in the queue")).toBeNull();
    expect(
      screen.queryByRole("heading", { name: /pick an item to decide on/i }),
    ).toBeNull();
  });
});

describe("theme", () => {
  it("switches data-theme between light and dark", async () => {
    renderRoute("/");
    await screen.findByRole("heading", { level: 1 });
    expect(document.documentElement).toHaveAttribute("data-theme", "light");

    await userEvent.click(
      screen.getByRole("button", { name: /switch to dark theme/i }),
    );
    expect(document.documentElement).toHaveAttribute("data-theme", "dark");

    await userEvent.click(
      screen.getByRole("button", { name: /switch to light theme/i }),
    );
    expect(document.documentElement).toHaveAttribute("data-theme", "light");
  });

  it("stores the preference, and nothing else", async () => {
    renderRoute("/");
    await screen.findByRole("heading", { level: 1 });
    await userEvent.click(
      screen.getByRole("button", { name: /switch to dark theme/i }),
    );

    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(window.localStorage.length).toBe(1);
  });
});

describe("shell review regressions", () => {
  it("handles malformed percent-encoded route segments without crashing", async () => {
    renderRoute("/projects/%");
    await screen.findByRole("heading", { level: 1 });
    expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
  });

  it("moves focus between UserMenu items with ArrowDown and ArrowUp", async () => {
    const user = userEvent.setup();
    renderRoute("/");
    await screen.findByRole("heading", { level: 1 });
    const trigger = screen.getByRole("button", { name: /synthetic admin/i });
    await user.click(trigger);
    const menu = screen.getByRole("menu");
    const items = within(menu).getAllByRole("menuitem");
    expect(items[0]).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(items[1]).toHaveFocus();
    await user.keyboard("{ArrowUp}");
    expect(items[0]).toHaveFocus();
  });
});

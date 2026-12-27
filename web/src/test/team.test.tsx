import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { serverAreas } from "./serverFixtures";

import teamSource from "../routes/TeamPage.tsx?raw";

import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { AuthProvider } from "../lib/auth";

/**
 * Node's undici Request rejects jsdom's AbortSignal as foreign-realm, which
 * would break every navigation the data router makes. Same stand-in as
 * routes.test.tsx.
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

function renderTeam(path = "/team") {
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  const utils = render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <RouterProvider router={router} />
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  return { ...utils, router };
}

async function renderTeamReady(path = "/team") {
  const utils = renderTeam(path);
  await screen.findByRole("heading", { level: 1, name: "Team" });
  return utils;
}

/** The six backend ATTENDANCE_STATUSES, as the legend spells them. */
const ATTENDANCE_LABELS = [
  "On time",
  "Late",
  "Late 15+",
  "No show",
  "Absent",
  "Off day",
];

/** The backend CHASE_STATES, plus the "All" pseudo-filter. */
const CHASE_LABELS = ["All", "Needs chase", "Chased", "Resolved"];

function currentTab(router: { state: { location: { search: string } } }) {
  return new URLSearchParams(router.state.location.search).get("tab");
}

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            data: {
              username: "synth_admin",
              display_name: "Synthetic Admin",
              role: "admin",
              must_change_password: false,
              // A live session payload must carry the server's complete areas map.
              areas: serverAreas("admin"),
            },
            meta: {},
            error: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    ),
  );
});

describe("Team sections", () => {
  it("opens on Tonight, with every section reachable as a tab", async () => {
    await renderTeamReady();

    const tablist = screen.getByRole("tablist", { name: "Team sections" });
    expect(
      within(tablist)
        .getAllByRole("tab")
        .map((tab) => tab.textContent),
    ).toEqual(["Tonight", "Attendance history", "Reports", "Performance"]);

    expect(screen.getByRole("tab", { name: "Tonight" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const panel = screen.getByRole("tabpanel");
    expect(panel).toHaveAttribute(
      "aria-labelledby",
      screen.getByRole("tab", { name: "Tonight" }).id,
    );
    expect(screen.getByRole("tab", { name: "Tonight" })).toHaveAttribute(
      "aria-controls",
      panel.id,
    );
  });

  it("puts the panel in the tab order, since a section can hold no control", async () => {
    await renderTeamReady();
    expect(screen.getByRole("tabpanel")).toHaveAttribute("tabindex", "0");
  });

  it.each(["tonight", "history", "reports"])(
    "gives the %s column strip a focusable, named scroll region",
    async (tab) => {
      await renderTeamReady(`/team?tab=${tab}`);

      const region = screen.getByRole("region", { name: "Column headers" });
      expect(region).toHaveAttribute("tabindex", "0");
      expect(region).toHaveClass("team-scroll");
    },
  );

  it("falls back to Tonight when ?tab= is unknown", async () => {
    await renderTeamReady("/team?tab=not-a-section");
    expect(screen.getByRole("tab", { name: "Tonight" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });
});

describe("Team Tonight", () => {
  it("shows the shift window, chase filters and the attendance legend", async () => {
    await renderTeamReady();

    expect(screen.getByText("Shift 18:00–03:00 (overnight)")).toBeVisible();

    const filters = screen.getByRole("group", { name: "Chase state:" });
    expect(
      within(filters)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(CHASE_LABELS);

    const legend = screen.getByRole("group", { name: "Attendance:" });
    expect(
      within(legend)
        .getAllByText(/./)
        .map((chip) => chip.textContent),
    ).toEqual(ATTENDANCE_LABELS);
  });

  it("shows four summary tiles whose figures are em dashes, not numbers", async () => {
    const { container } = await renderTeamReady();

    const tiles = container.querySelectorAll(".team-stat");
    expect(
      Array.from(tiles).map((tile) =>
        tile.querySelector(".team-stat__label")?.textContent,
      ),
    ).toEqual(["Scheduled", "Checked in", "Late / Late 15+", "Needs chase"]);

    tiles.forEach((tile) => {
      expect(tile.querySelector(".team-stat__figure")?.textContent).toContain(
        "—",
      );
      expect(
        within(tile as HTMLElement).getByText("Awaits W2 attendance API"),
      ).toBeVisible();
      expect(within(tile as HTMLElement).getByText("MOCKED")).toBeVisible();
    });
  });

  it("keeps the roster panel honestly empty, with no fabricated rows", async () => {
    const { container } = await renderTeamReady();

    expect(
      screen.getByRole("heading", { name: "Team Tonight — Roster & Chase State" }),
    ).toBeVisible();
    for (const column of [
      "Person",
      "Shift window",
      "Attendance",
      "Chase state",
      "Action",
    ]) {
      expect(
        within(screen.getByRole("group", { name: "Roster columns" })).getByText(
          column,
        ),
      ).toBeVisible();
    }

    expect(
      screen.getByText(/No roster data yet — awaits the W2 attendance API/),
    ).toBeVisible();
    expect(
      screen.getByText(/No sample names, check-in times or chase counts/),
    ).toBeVisible();

    // Nothing that could pass for a row, a count or a percentage.
    expect(container.querySelectorAll("table")).toHaveLength(0);
    expect(screen.queryAllByRole("row")).toHaveLength(0);
    const text = container.textContent ?? "";
    expect(text).not.toMatch(/\d+\s*of\s*\d+/);
    expect(text).not.toMatch(/\d+\s*%/);
  });

  it("carries a MOCKED chip on the page head, every tile and the record", async () => {
    await renderTeamReady();
    // Page head + four tiles + the record panel + the empty state, at least.
    expect(screen.getAllByText("MOCKED").length).toBeGreaterThanOrEqual(7);
  });

  it("flips aria-pressed when a chase-state filter is picked", async () => {
    const user = userEvent.setup();
    await renderTeamReady();

    const all = screen.getByRole("button", { name: "All" });
    const needsChase = screen.getByRole("button", { name: "Needs chase" });
    expect(all).toHaveAttribute("aria-pressed", "true");
    expect(needsChase).toHaveAttribute("aria-pressed", "false");

    await user.click(needsChase);

    expect(needsChase).toHaveAttribute("aria-pressed", "true");
    expect(all).toHaveAttribute("aria-pressed", "false");
    // The empty state owns up to the filter instead of silently dropping rows.
    expect(screen.getByText(/“Needs chase” filter is active/)).toBeVisible();
    expect(
      screen.getByText(/nothing is hidden today, because there are no rows yet/),
    ).toBeVisible();

    await user.click(all);
    expect(all).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByText(/filter is active/)).toBeNull();
  });
});

describe("Attendance history", () => {
  it("opens straight from ?tab=history", async () => {
    await renderTeamReady("/team?tab=history");

    expect(
      screen.getByRole("tab", { name: "Attendance history" }),
    ).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Tonight" })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    expect(
      screen.getByRole("heading", { name: "Attendance History Grid" }),
    ).toBeVisible();
  });

  it("shows the shift-range placeholder, the timezone note and the legend", async () => {
    await renderTeamReady("/team?tab=history");

    const range = screen.getByRole("button", { name: /Shift range:/ });
    expect(range).toBeDisabled();
    expect(range.textContent).toContain("—");
    expect(
      screen.getByText(
        "18:00–03:00 overnight · naive times localized to shift timezone",
      ),
    ).toBeVisible();

    const legend = screen.getByRole("group", { name: "Attendance:" });
    expect(
      within(legend)
        .getAllByText(/./)
        .map((chip) => chip.textContent),
    ).toEqual(ATTENDANCE_LABELS);
  });

  it("lays out Person × shift-day columns inside a scroller and stays empty", async () => {
    const { container } = await renderTeamReady("/team?tab=history");

    const header = screen.getByRole("group", {
      name: "Attendance history columns",
    });
    expect(
      within(header)
        .getAllByText(/./)
        .map((cell) => cell.textContent),
    ).toEqual([
      "Person",
      "Shift -6",
      "Shift -5",
      "Shift -4",
      "Shift -3",
      "Shift -2",
      "Shift -1",
      "Tonight",
    ]);
    // The header strip is what would widen the page at 390; it scrolls instead.
    expect(header.closest(".team-scroll")).not.toBeNull();

    expect(
      screen.getByText(/No attendance history yet — awaits the reconciled W2/),
    ).toBeVisible();
    expect(
      screen.getByText(/No sample dates, people or status cells are invented/),
    ).toBeVisible();
    expect(container.querySelectorAll("table")).toHaveLength(0);
    expect(screen.queryAllByRole("row")).toHaveLength(0);
  });
});

describe("Reports", () => {
  it("opens straight from ?tab=reports", async () => {
    await renderTeamReady("/team?tab=reports");

    expect(screen.getByRole("tab", { name: "Reports" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(
      screen.getByRole("heading", { name: "Per-shift Reports" }),
    ).toBeVisible();
    expect(
      screen.getByRole("heading", { name: "Shift Summary" }),
    ).toBeVisible();
  });

  it("shows the shift placeholder and the rating-scale note", async () => {
    await renderTeamReady("/team?tab=reports");

    const shift = screen.getByRole("button", { name: /Shift:/ });
    expect(shift).toBeDisabled();
    expect(shift.textContent).toContain("—");
    expect(
      screen.getByText("Ratings normalized 0–100 from legacy rebuild"),
    ).toBeVisible();
  });

  it("names every report column, including Status", async () => {
    await renderTeamReady("/team?tab=reports");

    const header = screen.getByRole("group", { name: "Report columns" });
    expect(
      within(header)
        .getAllByText(/./)
        .map((cell) => cell.textContent),
    ).toEqual(["Person", "Shift date", "Rating (0–100)", "Summary", "Status"]);
  });

  it("keeps the rollup figures as em dashes and both panels honest", async () => {
    const { container } = await renderTeamReady("/team?tab=reports");

    const rows = container.querySelectorAll(".team-rollup__row");
    expect(
      Array.from(rows).map((row) => [
        row.querySelector(".team-rollup__label")?.textContent,
        row.querySelector(".team-rollup__value")?.textContent?.slice(0, 1),
      ]),
    ).toEqual([
      ["Reports submitted", "—"],
      ["Average rating", "—"],
      ["Pending review", "—"],
    ]);

    expect(
      screen.getByText(/No shift reports yet — awaits the W2 reports API/),
    ).toBeVisible();
    expect(
      screen.getByText(/No sample reports, ratings or summaries are fabricated/),
    ).toBeVisible();
    expect(screen.getByText("No rollup yet")).toBeVisible();

    const text = container.textContent ?? "";
    expect(text).not.toMatch(/\d+\s*of\s*\d+/);
    expect(text).not.toMatch(/\d+\s*%/);
  });
});

describe("awaits chips", () => {
  /** The honest label each section shows, and nothing resembling a URL. */
  it.each([
    ["tonight", "awaits W2 attendance API"],
    ["history", "awaits reconciled W2 legacy import"],
    ["reports", "awaits W2 reports API"],
  ])("labels the %s section %s, never an invented endpoint path", async (tab, label) => {
    const { container } = await renderTeamReady(`/team?tab=${tab}`);

    expect(screen.getAllByText(label).length).toBeGreaterThan(0);

    // The backend lanes own the paths: this page must not print one it made up.
    const text = container.textContent ?? "";
    expect(text).not.toMatch(/\/w2\//);
    expect(text).not.toMatch(/awaits\s+\//);
  });
});

describe("Performance", () => {
  it("waits on the W3 API behind its own MOCKED chip", async () => {
    await renderTeamReady("/team?tab=performance");

    expect(screen.getByRole("tab", { name: "Performance" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(
      screen.getByRole("heading", { name: "Performance" }),
    ).toBeVisible();
    expect(screen.getByText("Nothing to show yet")).toBeVisible();
    expect(
      screen.getByText(
        /stays empty until the W3 performance and goals API lands/,
      ),
    ).toBeVisible();
    expect(screen.getAllByText("MOCKED").length).toBeGreaterThan(1);
  });
});

describe("tab navigation", () => {
  it("walks Tonight → history → reports → performance, syncing ?tab=", async () => {
    const user = userEvent.setup();
    const { router } = await renderTeamReady();

    // Default: Tonight, with no ?tab= written until something is picked.
    expect(currentTab(router)).toBeNull();
    expect(
      screen.getByText(/No roster data yet — awaits the W2 attendance API/),
    ).toBeVisible();

    await user.click(screen.getByRole("tab", { name: "Attendance history" }));
    expect(currentTab(router)).toBe("history");
    expect(
      screen.getByRole("tab", { name: "Attendance history" }),
    ).toHaveAttribute("aria-selected", "true");
    expect(
      screen.getByText(/No attendance history yet — awaits the reconciled W2/),
    ).toBeVisible();
    expect(screen.getAllByText("MOCKED").length).toBeGreaterThan(1);

    await user.click(screen.getByRole("tab", { name: "Reports" }));
    expect(currentTab(router)).toBe("reports");
    expect(screen.getByRole("tab", { name: "Reports" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(
      screen.getByText(/No shift reports yet — awaits the W2 reports API/),
    ).toBeVisible();
    expect(screen.getAllByText("MOCKED").length).toBeGreaterThan(1);

    await user.click(screen.getByRole("tab", { name: "Performance" }));
    expect(currentTab(router)).toBe("performance");
    expect(screen.getByRole("tab", { name: "Performance" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText("Nothing to show yet")).toBeVisible();
    expect(screen.getAllByText("MOCKED").length).toBeGreaterThan(1);

    // Only one panel is mounted at a time, so nothing off-screen is readable.
    expect(screen.getAllByRole("tabpanel")).toHaveLength(1);
    expect(screen.queryByText(/No roster data yet/)).toBeNull();
  });

  it("moves between tabs with the arrow keys", async () => {
    const user = userEvent.setup();
    const { router } = await renderTeamReady();

    screen.getByRole("tab", { name: "Tonight" }).focus();
    await user.keyboard("{ArrowRight}");

    expect(currentTab(router)).toBe("history");
    expect(screen.getByRole("tab", { name: "Attendance history" })).toHaveFocus();

    await user.keyboard("{ArrowLeft}");
    expect(currentTab(router)).toBe("tonight");
    expect(screen.getByRole("tab", { name: "Tonight" })).toHaveFocus();

    await user.keyboard("{End}");
    expect(currentTab(router)).toBe("performance");
    expect(screen.getByRole("tab", { name: "Performance" })).toHaveFocus();
  });

  it("keeps only the selected tab in the tab order", async () => {
    await renderTeamReady("/team?tab=reports");

    expect(screen.getByRole("tab", { name: "Reports" })).toHaveAttribute(
      "tabindex",
      "0",
    );
    expect(screen.getByRole("tab", { name: "Tonight" })).toHaveAttribute(
      "tabindex",
      "-1",
    );
  });
});

// M1 is a documentation correction: guard the stated history contract too.
it("documents that tab switching replaces history and Back returns to the previous page", () => {
  expect(teamSource).not.toContain("Back steps\n * between sections");
  expect(teamSource).toContain("Back returns to the previous page");
});

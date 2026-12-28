import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PRIMARY_NAV_ITEMS, TAB_BAR_PATHS } from "../app/AppShell";
import { CONTENT_MAX, columnEdge, consoleLayout } from "../app/BubbleField";
import bubblesCss from "../app/bubbles.css?raw";
import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import type { AreaMap, AuthUser } from "../lib/types";
import { serverAreas } from "./serverFixtures";

/**
 * Stage 4 integration: the shell's chrome (tab bar, breadcrumb, the MOCKED
 * strip that is gone) and Home's restyle, plus the bubble placement rule the
 * stage 2 screenshots caught — bubbles in the gutters, never behind the page
 * header or over a card.
 */

const state = vi.hoisted(() => ({
  user: null as AuthUser | null,
  status: "authenticated",
  isMocked: false,
  refreshSession: vi.fn(async () => null),
}));
vi.mock("../lib/auth", () => ({ useAuth: () => ({ ...state, logout: vi.fn() }) }));

class RouterRequest {
  url: string;
  method: string;
  signal?: AbortSignal;
  constructor(input: string | URL, init: { method?: string; signal?: AbortSignal } = {}) {
    this.url = String(input);
    this.method = init.method ?? "GET";
    this.signal = init.signal;
  }
}
vi.stubGlobal("Request", RouterRequest);

/** Three follow-ups the server really sent: two needing a chase, one chased. */
const attention = [
  { type: "attendance_followup", attendance_id: 91, person_id: 71, shift_date: "2026-12-22", chase_state: "needs_chase", person_display_name: "Synthetic One", person_slug: "one" },
  { type: "attendance_followup", attendance_id: 92, person_id: 72, shift_date: "2026-12-23", chase_state: "needs_chase", person_display_name: "Synthetic Two", person_slug: "two" },
  { type: "attendance_followup", attendance_id: 93, person_id: 73, shift_date: "2026-12-24", chase_state: "chased", person_display_name: "Synthetic Three", person_slug: "three" },
];

let homeRows: Record<string, unknown>[] = [];

const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
  const path = new URL(String(input), "http://test").pathname.replace("/api/v1/platform", "");
  const data =
    path === "/home"
      ? {
          role: state.user?.role ?? "admin",
          areas: state.user?.areas ?? serverAreas("admin"),
          summary: { active_people: 4, pending_attendance_followups: homeRows.length, recent_reports_7d: 2, users_total: 6 },
          needs_attention: homeRows,
        }
      : { items: [], total: 0 };
  return new Response(JSON.stringify({ data, meta: {}, error: null }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
});

function setUser(role: AuthUser["role"], areas?: AreaMap) {
  state.user = { id: role, username: role, displayName: `Test ${role}`, role, areas: areas ?? serverAreas(role) };
}

function mount(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  return render(
    <QueryClientProvider client={client}>
      <ThemeProvider>
        <RouterProvider router={router} />
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  homeRows = [];
  setUser("admin");
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("compact tab bar", () => {
  it("gates the Reviews nav item on the projects area, like its route", () => {
    const reviews = PRIMARY_NAV_ITEMS.find((item) => item.to === "/reviews");
    expect(reviews?.area).toBe("projects");
  });

  it("carries Home, Team, Projects and Reviews, and keeps the rest in Menu", async () => {
    mount("/");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    const bar = screen.getByRole("navigation", { name: "Primary (compact)" });
    expect(within(bar).getAllByRole("link").map((link) => link.textContent)).toEqual([
      "Home",
      "Team",
      "Projects",
      "Reviews",
    ]);
    expect(within(bar).getByRole("button", { name: /navigation menu/i })).toBeInTheDocument();
    // Performance and People are reachable, but through the drawer, not the bar.
    expect(within(bar).queryByText("Performance")).toBeNull();
    const topbar = screen.getByRole("navigation", { name: "Primary" });
    expect(within(topbar).getByRole("link", { name: /Performance/ })).toBeInTheDocument();
  });

  it("drops both projects tabs for a session that may not read projects", async () => {
    const areas = { ...serverAreas("manager"), projects: { read: false, write: false } };
    setUser("manager", areas);
    mount("/");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    const bar = screen.getByRole("navigation", { name: "Primary (compact)" });
    expect(within(bar).getAllByRole("link").map((link) => link.textContent)).toEqual(["Home", "Team"]);
  });

  it("names only paths the primary nav knows", () => {
    for (const path of TAB_BAR_PATHS) {
      expect(PRIMARY_NAV_ITEMS.some((item) => item.to === path)).toBe(true);
    }
  });
});

describe("breadcrumb", () => {
  it("is dropped on a top-level page, where it only repeats the title", async () => {
    mount("/");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
  });

  it("is kept on a nested page, where it is the way back", async () => {
    mount("/projects/12");
    await screen.findByRole("navigation", { name: "Breadcrumb" });
    const trail = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(trail).getByRole("link", { name: "Projects" })).toBeInTheDocument();
  });
});

describe("MOCKED strip", () => {
  it("is gone from the shell: signed-in records are never labelled mocked", async () => {
    homeRows = attention;
    mount("/");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(screen.queryByTestId("mock-strip")).toBeNull();
    expect(screen.queryByText("MOCKED")).toBeNull();
  });
});

describe("Home", () => {
  /* Stage 6 replaced the chase-state band with an age band: GET /home only
     ever returns rows that still need a chase (read_routes.py filters on it),
     so that chart was one bar every time. The dates are relative to the day
     this runs, because a bucket is a subtraction against today. */
  const daysAgo = (days: number) => {
    const day = new Date();
    day.setDate(day.getDate() - days);
    return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
  };

  it("groups the follow-ups it was sent by how long they have waited", async () => {
    homeRows = [
      { ...attention[0], shift_date: daysAgo(0) },
      { ...attention[1], shift_date: daysAgo(2) },
      { ...attention[2], shift_date: daysAgo(12) },
    ];
    mount("/");
    const breakdown = await screen.findByRole("list", { name: /Follow-ups by age/i });
    const rows = within(breakdown).getAllByRole("listitem");
    expect(rows.map((row) => row.textContent)).toEqual(["Today1", "1–3 days1", "8–30 days1"]);
  });

  it("draws no breakdown when the server sent no rows to count", async () => {
    mount("/");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(screen.queryByRole("list", { name: /Follow-ups by age/i })).toBeNull();
  });
});

describe("bubble placement", () => {
  it.each([
    [1440, 900],
    [1280, 800],
  ])("keeps every bubble out of the %ix%i content column", (w, h) => {
    const edge = columnEdge(w);
    for (const bubble of consoleLayout(w, h)) {
      const centre = bubble.x + bubble.d / 2;
      expect(centre < edge || centre > w - edge).toBe(true);
    }
  });

  it("widens the gutter with the viewport and never goes below the column padding", () => {
    expect(columnEdge(1920)).toBe((1920 - CONTENT_MAX) / 2 + 24);
    expect(columnEdge(1440)).toBe((1440 - CONTENT_MAX) / 2 + 24);
    // Below the column's own maximum there is no gutter left but the padding.
    expect(columnEdge(1280)).toBe(24);
  });

  it("masks the content column out of the field, so no halo can reach a card", () => {
    expect(bubblesCss).toMatch(/mask-image/);
    expect(bubblesCss).toMatch(/--workarea-max/);
  });
});

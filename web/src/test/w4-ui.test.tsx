/**
 * W4 UI fixes on top of the W3 read pages, each one a QA finding from the W3
 * gate (screenshots live with that gate's QA receipts, outside this repo):
 *
 * 1. Home's "What needs me" showed raw wire values (`attendance_followup`,
 *    `needs_chase`) and a bare `person_id`.
 * 2. The Users tile rendered an em dash for every non-admin, because
 *    `users_total` is null for anyone without the administration capability.
 * 3. A table that scrolls sideways gave no sign that columns were off-screen.
 * 4. The Administration table broke usernames and roles mid-word
 *    ("qa_manage r") instead of scrolling.
 * 5. `/people/abc` and `/performance/abc` fetched an id the backend cannot
 *    accept, and answered the 422 with "Data is unavailable" rather than the
 *    generic not-found every other refusal uses.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within, cleanup } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import type { AuthUser } from "../lib/types";
import { serverAreas } from "./serverFixtures";
import w3Css from "../components/w3/w3.css?raw";

const state = vi.hoisted(() => ({
  user: null as AuthUser | null, status: "authenticated", isMocked: false,
  refreshSession: vi.fn(async () => null),
}));
vi.mock("../lib/auth", () => ({ useAuth: () => ({ ...state, logout: vi.fn() }) }));
class RouterRequest {
  url: string; method: string; signal?: AbortSignal;
  constructor(input: string | URL, init: { method?: string; signal?: AbortSignal } = {}) { this.url = String(input); this.method = init.method ?? "GET"; this.signal = init.signal; }
}
/** The exact rows backend/app/platform/read_routes.py serializes. */
const person = { id: 71, slug: "synthetic-person", display_name: "Synthetic Person", active: true, sort_order: 1, created_at: "2026-12-20" };
const attention = { type: "attendance_followup", attendance_id: 91, person_id: 71, shift_date: "2026-12-22", chase_state: "needs_chase" };
/** `qa_manager` is the username the W3 gate screenshot broke as "qa_manage r". */
const platformUser = { id: 81, username: "qa_manager", display_name: "Synthetic User", role: "qa_reviewer", active: true, must_change_password: false, created_at: "2026-12-20", last_login_at: null };

let payloads: Record<string, unknown>;
let statusFor: Record<string, number>;
let held: boolean;
const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
  const path = new URL(String(input), "http://test").pathname.replace("/api/v1/platform", "");
  if (held) return new Promise<Response>(() => {});
  const code = statusFor[path] ?? 200;
  const error = code === 422
    ? { code: "validation_error", message: "Invalid id" }
    : { code: "not_found", message: "Not found" };
  return new Response(JSON.stringify({ data: code === 200 ? payloads[path] : null, meta: {}, error: code === 200 ? null : error }), { status: code, headers: { "Content-Type": "application/json" } });
});
function setUser(role: string) {
  state.user = { id: role, username: role, displayName: `Test ${role}`, role: role as AuthUser["role"], areas: serverAreas(role) };
}
function mount(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  render(<QueryClientProvider client={client}><ThemeProvider><RouterProvider router={router} /></ThemeProvider></QueryClientProvider>);
  return router;
}
function homePayload(role: string, usersTotal: number | null) {
  return { role, areas: serverAreas(role), summary: { active_people: 12, pending_attendance_followups: 2, recent_reports_7d: 8, users_total: usersTotal }, needs_attention: [attention] };
}
beforeEach(() => {
  vi.stubGlobal("Request", RouterRequest);
  vi.stubGlobal("fetch", fetchMock); fetchMock.mockClear();
  state.status = "authenticated"; state.isMocked = false;
  state.refreshSession.mockReset(); state.refreshSession.mockImplementation(async () => null);
  statusFor = {}; held = false; setUser("admin");
  payloads = {
    "/home": homePayload("admin", 15),
    "/people": { items: [person], total: 1 },
    "/people/71": { ...person, activity_counts: { evaluations: 4, feedback: 6, reports: 8, attendance: 18 } },
    "/performance": { items: [{ person_id: 71, slug: person.slug, display_name: person.display_name, active: true, evaluation_count: 4, latest_rating: 4.5, feedback_count: 6 }], totals: { people_count: 1, evaluation_count: 4, feedback_count: 6 } },
    "/performance/71": { person_id: 71, slug: person.slug, display_name: person.display_name, active: true, evaluation_count: 1, latest_rating: 87, feedback_count: 1, evaluations: [], feedback: [] },
    "/administration/overview": { users_total: 15, active_users: 14, admins_count: 2, active_sessions_count: 3, role_area_map: { qa_reviewer: serverAreas("manager") } },
    "/administration/users": { items: [platformUser], total: 1 },
  };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Home: readable attention rows (QA 1)", () => {
  it("labels the wire values and references the person by id, linked for a reader", async () => {
    mount("/");
    await screen.findByText("Attendance follow-up");
    const needsMe = screen.getByRole("region", { name: "What needs me" });
    expect(within(needsMe).getByText("Attendance follow-up")).toBeInTheDocument();
    expect(within(needsMe).getByText("Needs chase")).toBeInTheDocument();
    expect(needsMe.textContent).not.toMatch(/attendance_followup|needs_chase/);
    // No name is invented: the payload carries a numeric id and nothing else.
    const link = within(needsMe).getByRole("link", { name: `Person #${attention.person_id}` });
    expect(link).toHaveAttribute("href", `/people/${attention.person_id}`);
  });
  it("humanizes an attention value this build has no label for", async () => {
    payloads["/home"] = { ...homePayload("admin", 15), needs_attention: [{ ...attention, chase_state: "awaiting_manager" }] };
    mount("/");
    // The row and the breakdown group beside it both read it back as prose.
    await screen.findAllByText("Awaiting manager");
    const needsMe = screen.getByRole("region", { name: "What needs me" });
    expect(within(needsMe).getByText("Awaiting manager")).toBeInTheDocument();
  });
  it("keeps the person reference plain text when the visitor cannot read people", async () => {
    setUser("nobody"); state.user!.areas!.home.read = true;
    payloads["/home"] = { ...homePayload("nobody", null), areas: state.user!.areas };
    mount("/");
    await screen.findByText(`Person #${attention.person_id}`);
    const needsMe = screen.getByRole("region", { name: "What needs me" });
    expect(within(needsMe).getByText(`Person #${attention.person_id}`)).toBeInTheDocument();
    expect(within(needsMe).queryByRole("link")).toBeNull();
  });
});

describe("Home: the Users tile is admin-only (QA 2)", () => {
  it("omits it for a viewer whose users_total is null", async () => {
    setUser("viewer"); payloads["/home"] = homePayload("viewer", null);
    mount("/");
    await screen.findByText("12");
    expect(screen.queryByText("Users")).toBeNull();
    expect(screen.getByRole("region", { name: "What needs me" })).toBeInTheDocument();
  });
  it("never flashes an empty tile for a viewer while the read is in flight", () => {
    setUser("viewer"); held = true;
    mount("/");
    expect(screen.queryByText("Users")).toBeNull();
  });
  it("holds the loading placeholder for an admin, then the count", async () => {
    held = true;
    mount("/");
    expect(screen.getByText("Users")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    cleanup();
    held = false;
    mount("/");
    expect(await screen.findByText("15")).toBeInTheDocument();
    expect(screen.getByText("Users")).toBeInTheDocument();
  });
});

describe("Tables: off-screen columns (QA 3)", () => {
  /** jsdom lays nothing out, so the overflow has to be stated. */
  function setOverflow(overflowing: boolean) {
    Object.defineProperty(HTMLElement.prototype, "scrollWidth", { configurable: true, value: overflowing ? 650 : 320 });
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, value: 320 });
  }
  afterEach(() => {
    Reflect.deleteProperty(HTMLElement.prototype, "scrollWidth");
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
  });
  it("hints, labels and reaches the scroll region by keyboard when it overflows", async () => {
    setOverflow(true);
    mount("/administration");
    const region = await screen.findByRole("region", { name: "Platform users" });
    expect(region).toHaveAttribute("tabindex", "0");
    // Resolved through the region's own description, not by page-wide text:
    // every overflowing table on the page carries its own hint.
    const described = region.getAttribute("aria-describedby");
    expect(described).toBeTruthy();
    expect(document.getElementById(described!)).toHaveTextContent(/scroll sideways to see more columns/i);
  });
  it("says nothing when every column fits", async () => {
    setOverflow(false);
    mount("/administration");
    await screen.findByRole("region", { name: "Platform users" });
    expect(screen.queryByText(/scroll sideways/i)).toBeNull();
  });
});

describe("Tables: no mid-word breaks (QA 4)", () => {
  it("renders the username and role whole", async () => {
    mount("/administration");
    const region = await screen.findByRole("region", { name: "Platform users" });
    expect(within(region).getByText(platformUser.username)).toBeInTheDocument();
    expect(within(region).getByText(platformUser.role)).toBeInTheDocument();
  });
  it("leaves table cells on the default wrapping rules", () => {
    // Asserted against the stylesheet because jsdom resolves no layout: the
    // bug was `overflow-wrap: anywhere` on `.w3-table td`, which breaks
    // `qa_manager` mid-word instead of letting the scroller scroll.
    const cellRules = w3Css.split("\n").filter((line: string) => /^\.w3-table (td|th)/.test(line.trim()));
    expect(cellRules.length).toBeGreaterThan(0);
    for (const rule of cellRules) expect(rule).not.toMatch(/anywhere|break-all|break-word/);
    expect(w3Css).toMatch(/\.w3-table (td|th)[^{]*\{[^}]*overflow-wrap:\s*normal/);
  });
});

describe("Detail routes: unusable ids (QA 5)", () => {
  it.each(["/people/abc", "/performance/abc", "/people/0", "/performance/-1", "/people/1.5"])("answers %s with the generic not-found and no request", path => {
    mount(path);
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it.each(["/people/71", "/performance/71"])("still reads %s for a positive integer id", async path => {
    mount(path);
    await screen.findByText(person.display_name);
    expect(fetchMock).toHaveBeenCalled();
  });
  it.each([["/people/71", "/people/71"], ["/performance/71", "/performance/71"]])("treats a 422 on %s as not-found", async (path, endpoint) => {
    statusFor[endpoint] = 422;
    mount(path);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.queryByText(/Data is unavailable/i)).toBeNull();
  });
  it("leaves a 503 on a detail read as the unavailable state", async () => {
    statusFor["/people/71"] = 503;
    mount("/people/71");
    expect(await screen.findByText(/Data is unavailable/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
  });
});

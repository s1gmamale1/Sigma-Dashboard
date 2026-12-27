import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within, waitFor, cleanup } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { getUserAreas } from "../lib/areas";
import type { AuthUser } from "../lib/types";

const state = vi.hoisted(() => ({ user: null as AuthUser | null, status: "authenticated", isMocked: false }));
vi.mock("../lib/auth", () => ({ useAuth: () => ({ ...state, logout: vi.fn() }) }));
class RouterRequest {
  url: string; method: string; signal?: AbortSignal;
  constructor(input: string | URL, init: { method?: string; signal?: AbortSignal } = {}) { this.url = String(input); this.method = init.method ?? "GET"; this.signal = init.signal; }
}
const person = { id: 71, slug: "synthetic-person", display_name: "Synthetic Person", active: true, sort_order: 1, created_at: "2026-12-20" };
const platformUser = { id: 81, username: "synthetic_user", display_name: "Synthetic User", role: "viewer", active: true, must_change_password: false, created_at: "2026-12-20", last_login_at: null };
function setUser(role: AuthUser["role"]) {
  const user = { id: role, username: role, displayName: `Test ${role}`, role };
  state.user = { ...user, areas: getUserAreas(user) };
}
let payloads: Record<string, unknown>;
let status: number;
const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
  const path = new URL(String(input), "http://test").pathname.replace("/api/v1/platform", "");
  return new Response(JSON.stringify({ data: status === 200 ? payloads[path] : null, meta: {}, error: status === 200 ? null : { code: "not_found", message: "Not found" } }), { status, headers: { "Content-Type": "application/json" } });
});
function mount(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  render(<QueryClientProvider client={client}><ThemeProvider><RouterProvider router={router} /></ThemeProvider></QueryClientProvider>);
  return router;
}
beforeEach(() => {
  vi.stubGlobal("Request", RouterRequest);
  vi.stubGlobal("fetch", fetchMock); fetchMock.mockClear();
  state.status = "authenticated"; state.isMocked = false; status = 200; setUser("admin");
  payloads = {
    "/home": { role: "admin", areas: state.user!.areas, summary: { active_people: 12, pending_attendance_followups: 2, recent_reports_7d: 8, users_total: 15 }, needs_attention: [{ title: "Synthetic follow-up", count: 2 }] },
    "/performance": { items: [{ person_id: 71, slug: person.slug, display_name: person.display_name, active: true, evaluation_count: 4, latest_rating: 4.5, feedback_count: 6 }], totals: { people_count: 1, evaluation_count: 4, feedback_count: 6 } },
    "/performance/71": { person, evaluations: [{ rating: 4.5, notes: "Synthetic evaluation" }], feedback: [{ content: "Synthetic feedback" }] },
    "/people": { items: [person], total: 1 },
    "/people/71": { profile: person, activity_counts: { evaluations: 4, feedback: 6 } },
    "/administration/overview": { users_total: 15, active_users: 14, admins_count: 2, active_sessions_count: 3, role_area_map: { admin: state.user!.areas } },
    "/administration/users": { items: [platformUser], total: 1 },
    "/administration/users/81": platformUser,
  };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("server area navigation and guards", () => {
  it.each(["admin", "manager", "viewer", "lead"] as const)("gates desktop and mobile navigation for %s", async role => {
    setUser(role); state.user!.areas!.performance.read = false;
    mount("/people");
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(within(nav).queryByRole("link", { name: "Performance" })).toBeNull();
    expect(within(nav).getByRole("link", { name: "People" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Projects" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Reviews" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: new RegExp(`Test ${role}`) }));
    expect(screen.queryByRole("menuitem", { name: "Administration" }) !== null).toBe(role === "admin");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByLabelText("Open navigation menu"));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).queryByRole("link", { name: "Performance" })).toBeNull();
    expect(within(dialog).queryByRole("link", { name: "Administration" }) !== null).toBe(role === "admin");
  });
  it.each(["/", "/team", "/performance", "/performance/71", "/people", "/people/71", "/administration", "/admin"])("denies unauthorized %s without any data request", path => {
    state.user!.areas = Object.fromEntries(Object.keys(state.user!.areas!).map(k => [k, { read: false, write: false }])) as AuthUser["areas"];
    mount(path);
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/403|forbidden/i);
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it.each(["manager", "viewer", "lead"] as const)("conceals administration from %s", role => {
    setUser(role); mount("/administration");
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it("honors an explicit lead grant", async () => {
    state.user!.role = "lead"; mount("/administration");
    expect(await screen.findByRole("table", { name: "Platform users" })).toBeInTheDocument();
  });
  it.each(["/hq", "/ask-viper", "/goals", "/projects/demo/topics", "/topics"])("holds decision surfaces out: %s", path => {
    mount(path);
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /HQ|Ask Viper|Goals|topics/i })).toBeNull();
  });
});

describe("W3 read pages", () => {
  it("renders home summary, attention, access and readable quick links", async () => {
    setUser("viewer"); payloads["/home"] = { ...(payloads["/home"] as object), role: "viewer", areas: state.user!.areas };
    mount("/");
    expect(await screen.findByText("Synthetic follow-up")).toBeInTheDocument();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Quick links" })).queryByRole("link", { name: "Administration" })).toBeNull();
  });
  it("loads performance totals, filters by period, and opens evaluations and feedback", async () => {
    mount("/performance");
    await screen.findByRole("link", { name: person.display_name });
    await userEvent.selectOptions(screen.getByLabelText("Period"), "90");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("days=90"), expect.objectContaining({ credentials: "include" })));
    await userEvent.click(await screen.findByRole("link", { name: person.display_name }));
    expect(await screen.findByText("Synthetic evaluation")).toBeInTheDocument();
    expect(screen.getByText("Synthetic feedback")).toBeInTheDocument();
  });
  it("filters people locally, requests active-only, and opens real activity counts", async () => {
    mount("/people");
    await screen.findByRole("link", { name: person.display_name });
    await userEvent.type(screen.getByLabelText("Search people"), "no-match");
    expect(screen.getByText("No people match your search.")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await userEvent.clear(screen.getByLabelText("Search people"));
    await userEvent.click(screen.getByLabelText("Active only"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("active_only=true"), expect.anything()));
    await userEvent.click(await screen.findByRole("link", { name: person.display_name }));
    expect(await screen.findByRole("region", { name: "Activity counts" })).toHaveTextContent("evaluations4feedback6");
  });
  it("renders server permission matrix and inspects a user", async () => {
    mount("/administration");
    expect(await screen.findByRole("table", { name: "Role and area permissions" })).toHaveTextContent("Read and write");
    await userEvent.click(await screen.findByRole("button", { name: "Synthetic User" }));
    expect(await screen.findByRole("region", { name: "User details" })).toBeInTheDocument();
    expect(await screen.findByText("Password change required")).toBeInTheDocument();
  });
  it("renders missing inspected user without disclosure", async () => {
    mount("/administration");
    await screen.findByRole("button", { name: "Synthetic User" }); status = 404;
    await userEvent.click(screen.getByRole("button", { name: "Synthetic User" }));
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/403|forbidden/i);
  });
  it.each(["/", "/performance", "/people"])("viewer has zero write controls on %s", async path => {
    setUser("viewer"); mount(path);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: /create|edit|sync|manage|delete|save|add/i })).toBeNull();
    expect(screen.queryByRole("link", { name: /create|edit|sync|manage|delete|save|add/i })).toBeNull();
  });
  it.each(["/", "/performance", "/people", "/administration", "/performance/71", "/people/71"])("preview %s has MOCKED, no network and no invented records", path => {
    state.isMocked = true; state.user!.isMocked = true; mount(path);
    expect(screen.getAllByText("MOCKED").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Preview only. No live data is loaded.").length).toBeGreaterThan(0);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toMatch(/Synthetic Person|Synthetic User|4\.5|2026-12/);
    expect(screen.queryByRole("table")).toBeNull();
  });
  it.each(["/", "/performance", "/people", "/administration"])("shows honest empty response on %s", async path => {
    payloads["/home"] = { role: "admin", areas: state.user!.areas, summary: { active_people: 0, pending_attendance_followups: 0, recent_reports_7d: 0, users_total: 0 }, needs_attention: [] };
    payloads["/performance"] = { items: [], totals: { people_count: 0, evaluation_count: 0, feedback_count: 0 } };
    payloads["/people"] = { items: [], total: 0 };
    payloads["/administration/overview"] = { users_total: 0, active_users: 0, admins_count: 0, active_sessions_count: 0, role_area_map: {} };
    payloads["/administration/users"] = { items: [], total: 0 };
    mount(path);
    const messages = { "/": "Nothing needs attention.", "/performance": "No performance records for this period.", "/people": "No people to show.", "/administration": "No users to show." };
    expect(await screen.findByText(messages[path as keyof typeof messages])).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
  });
  it.each(["/performance/71", "/people/71"])("returns generic detail not-found on %s", async path => {
    status = 404; mount(path);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Synthetic Person|403|forbidden/i);
  });
  it.each(["/", "/performance", "/people", "/administration"])("handles unavailable %s honestly", async path => {
    status = 503; mount(path);
    expect((await screen.findAllByText("Data is unavailable. Try again later.")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("table")).toBeNull();
  });
});

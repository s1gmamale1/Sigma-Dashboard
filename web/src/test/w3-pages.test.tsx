import { QueryClient, QueryClientProvider, type Query } from "@tanstack/react-query";
import { act, render, screen, within, waitFor, cleanup } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import type { AuthUser } from "../lib/types";
import { formatDate } from "../components/w3/primitives";
import { serverAreas } from "./serverFixtures";

const state = vi.hoisted(() => ({
  user: null as AuthUser | null, status: "authenticated", isMocked: false,
  // A 401 on a protected read reconciles through the real provider's
  // `refreshSession`; these page tests only need to count the asks.
  refreshSession: vi.fn(async () => null),
}));
vi.mock("../lib/auth", () => ({ useAuth: () => ({ ...state, logout: vi.fn() }) }));
class RouterRequest {
  url: string; method: string; signal?: AbortSignal;
  constructor(input: string | URL, init: { method?: string; signal?: AbortSignal } = {}) { this.url = String(input); this.method = init.method ?? "GET"; this.signal = init.signal; }
}
const person = { id: 71, slug: "synthetic-person", display_name: "Synthetic Person", active: true, sort_order: 1, created_at: "2026-12-20" };
const platformUser = { id: 81, username: "synthetic_user", display_name: "Synthetic User", role: "viewer", active: true, must_change_password: false, created_at: "2026-12-20", last_login_at: null };
/**
 * The exact rows backend/app/platform/read_routes.py serializes: the
 * `needs_attention` item from GET /home, the `_EVALUATION_FIELDS` and
 * `_FEEDBACK_FIELDS` allowlists from GET /performance/{person_id}, and the flat
 * `_performance_summary` those two sit beside. The field names are the
 * contract: a page that cannot label them shows the visitor nothing real.
 */
const attention = { type: "attendance_followup", attendance_id: 91, person_id: 71, shift_date: "2026-12-22", chase_state: "needs_chase" };
// `grade` is a closed set in backend/app/schemas.py: Over | Good | Average | Under.
const evaluation = { id: 11, person_id: 71, period_start: "2026-12-01", period_end: "2026-12-31", grade: "Over", what: "Synthetic what", how: "Synthetic how", why: "Synthetic why", composite_score: 87, created_at: "2026-12-20T12:00:00Z", updated_at: "2026-12-21T12:00:00Z" };
const feedbackRow = { id: 21, person_id: 71, feedback_date: "2026-12-18", note: "Synthetic feedback note", source: "weekly_review", grade_adjustment: 1, created_at: "2026-12-18T12:00:00Z" };
const performanceSummary = { person_id: 71, slug: person.slug, display_name: person.display_name, active: true, evaluation_count: 1, latest_rating: 87, feedback_count: 1 };
/** Per page, a record only the successful payload could have put on screen. */
const marker: Record<string, string> = {
  // The person reference as the page renders it (W4 QA 1): still a value only
  // the successful payload could have put on screen, and unique on it — the
  // chase state is now also counted in Home's chase-state breakdown.
  "/": `Person #${attention.person_id}`,
  "/performance": person.display_name,
  "/people": person.display_name,
  "/administration": platformUser.display_name,
  "/performance/71": evaluation.what,
  "/people/71": person.display_name,
};
function setUser(role: AuthUser["role"]) {
  // The server is the sole authority on areas, and it knows exactly three roles
  // (backend/app/permissions.py).
  state.user = { id: role, username: role, displayName: `Test ${role}`, role, areas: serverAreas(role) };
}
let payloads: Record<string, unknown>;
let status: number;
/** Per-endpoint overrides of `status`, so one read can be refused while its
 * siblings keep answering 200. Keyed by path, so the two performance list
 * filters (`?days=`) share one entry. */
let statusFor: Record<string, number>;
/**
 * Statuses answered with headers and nothing else: `json()` never settles, the
 * way a hung proxy or a half-closed connection leaves a refusal. `bodiesHeld`
 * counts the stalled bodies nothing has released yet, so a read that acts on the
 * status is also shown not to leak the body it skipped.
 */
let stalledStatuses: Set<number>;
let bodiesHeld: number;
function stalledResponse(code: number): Response {
  bodiesHeld += 1;
  return {
    ok: false, status: code, headers: new Headers({ "Content-Type": "application/json" }),
    body: { cancel: async () => { bodiesHeld -= 1; } },
    json: () => new Promise<never>(() => {}),
    text: () => new Promise<never>(() => {}),
  } as unknown as Response;
}
const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
  const path = new URL(String(input), "http://test").pathname.replace("/api/v1/platform", "");
  const code = statusFor[path] ?? status;
  if (stalledStatuses.has(code)) return stalledResponse(code);
  const error = code === 401
    ? { code: "unauthenticated", message: "Not authenticated" }
    : { code: "not_found", message: "Not found" };
  return new Response(JSON.stringify({ data: code === 200 ? payloads[path] : null, meta: {}, error: code === 200 ? null : error }), { status: code, headers: { "Content-Type": "application/json" } });
});
function mount(path: string, gcTime = 0) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime } } });
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  render(<QueryClientProvider client={client}><ThemeProvider><RouterProvider router={router} /></ThemeProvider></QueryClientProvider>);
  return { router, client };
}
beforeEach(() => {
  vi.stubGlobal("Request", RouterRequest);
  vi.stubGlobal("fetch", fetchMock); fetchMock.mockClear();
  state.status = "authenticated"; state.isMocked = false;
  // Reset, not just clear: a test that makes the reconciliation do something
  // (close the gate, unmount the page) may not leave that behind for the next.
  state.refreshSession.mockReset(); state.refreshSession.mockImplementation(async () => null);
  status = 200; statusFor = {}; stalledStatuses = new Set(); bodiesHeld = 0; setUser("admin");
  payloads = {
    "/home": { role: "admin", areas: state.user!.areas, summary: { active_people: 12, pending_attendance_followups: 2, recent_reports_7d: 8, users_total: 15 }, needs_attention: [attention] },
    "/performance": { items: [{ person_id: 71, slug: person.slug, display_name: person.display_name, active: true, evaluation_count: 4, latest_rating: 4.5, feedback_count: 6 }], totals: { people_count: 1, evaluation_count: 4, feedback_count: 6 } },
    "/performance/71": { ...performanceSummary, evaluations: [evaluation], feedback: [feedbackRow] },
    "/people": { items: [person], total: 1 },
    "/people/71": { ...person, activity_counts: { evaluations: 4, feedback: 6, reports: 8, attendance: 18 } },
    "/administration/overview": { users_total: 15, active_users: 14, admins_count: 2, active_sessions_count: 3, role_area_map: { admin: state.user!.areas } },
    "/administration/users": { items: [platformUser], total: 1 },
    "/administration/users/81": platformUser,
  };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("server area navigation and guards", () => {
  it.each(["admin", "manager", "viewer"] as const)("gates desktop and mobile navigation for %s", async role => {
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
  it.each(["/", "/team", "/performance", "/performance/71", "/people", "/people/71", "/projects", "/projects/demo", "/administration", "/admin"])("denies unauthorized %s without any data request", path => {
    state.user!.areas = Object.fromEntries(Object.keys(state.user!.areas!).map(k => [k, { read: false, write: false }])) as AuthUser["areas"];
    mount(path);
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/403|forbidden/i);
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it.each(["manager", "viewer"] as const)("conceals administration from %s", role => {
    setUser(role); mount("/administration");
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it("honors an explicit grant the role alone would not imply", async () => {
    // The server's map is the only authority: a viewer it grants administration
    // to gets administration, and no role-shaped guess overrides it.
    setUser("viewer"); state.user!.areas = serverAreas("admin"); mount("/administration");
    expect(await screen.findByRole("table", { name: "Platform users" })).toBeInTheDocument();
  });
  it.each(["admin", "manager", "viewer"] as const)("gates the projects area for %s", async role => {
    setUser(role); state.user!.areas!.projects.read = false;
    mount("/projects");
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(within(nav).queryByRole("link", { name: "Projects" })).toBeNull();
    await userEvent.click(screen.getByLabelText("Open navigation menu"));
    expect(within(screen.getByRole("dialog")).queryByRole("link", { name: "Projects" })).toBeNull();
  });
  it("shows the projects placeholder and its nav item when the server grants the area", () => {
    setUser("viewer"); mount("/projects");
    expect(screen.getByRole("navigation", { name: "Primary" })).toBeInTheDocument();
    expect(within(screen.getByRole("navigation", { name: "Primary" })).getByRole("link", { name: "Projects" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
  });
  it("conceals one project record behind the same area grant", () => {
    setUser("viewer"); state.user!.areas!.projects.read = false;
    mount("/projects/demo");
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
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
    // Codex R2 Important 2: the attention row's own backend fields, not a
    // placeholder standing where the page could not read them. W4 QA 1 reads
    // the wire enums as prose and the bare person_id as a reference, so those
    // three fields are asserted by their rendered form.
    /* Once, as this row's own chase state. The band beside it counts follow-up
       *ages* now: GET /home only ever returns rows that still need a chase, so
       a chart of that state was one bar saying "all of them". */
    expect(await screen.findAllByText("Needs chase")).toHaveLength(1);
    /* "What needs me" is one compact row per follow-up now rather than a
       labelled field stack: every actionable fact is still on screen, read as
       prose, and the raw `attendance_id` — an internal reference nobody can act
       on — is gone from the page. */
    const needsMe = screen.getByRole("region", { name: "What needs me" });
    const row = within(needsMe).getByRole("listitem");
    for (const value of ["Attendance follow-up", formatDate(attention.shift_date), "Needs chase", `Person #${attention.person_id}`]) {
      expect(within(row).getByText(value)).toBeInTheDocument();
    }
    expect(row.textContent).not.toContain(String(attention.attendance_id));
    expect(screen.queryByText("Record details are unavailable.")).toBeNull();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Quick links" })).queryByRole("link", { name: "Administration" })).toBeNull();
    // W4: projects is one of the areas the session reports, so Home links to it
    // and names the access level the server granted.
    expect(within(screen.getByRole("region", { name: "Quick links" })).getByRole("link", { name: "Projects" })).toHaveAttribute("href", "/projects");
    const access = screen.getByRole("region", { name: "Your access" });
    expect(within(access).getByText("Projects").nextElementSibling?.textContent).toBe("Read only");
  });
  it("drops the projects quick link when the session cannot read the area", async () => {
    setUser("manager"); state.user!.areas!.projects.read = false;
    payloads["/home"] = { ...(payloads["/home"] as object), role: "manager", areas: state.user!.areas };
    mount("/");
    await screen.findByRole("region", { name: "Quick links" });
    expect(within(screen.getByRole("region", { name: "Quick links" })).queryByRole("link", { name: "Projects" })).toBeNull();
    expect(within(screen.getByRole("region", { name: "Your access" })).getByText("Projects").nextElementSibling?.textContent).toBe("No access");
  });
  it("names write access to projects for a manager", async () => {
    setUser("manager");
    payloads["/home"] = { ...(payloads["/home"] as object), role: "manager", areas: state.user!.areas };
    mount("/");
    await screen.findByRole("region", { name: "Your access" });
    expect(within(screen.getByRole("region", { name: "Your access" })).getByText("Projects").nextElementSibling?.textContent).toBe("Read and write");
  });
  it("loads performance totals, filters by period, and opens evaluations and feedback", async () => {
    mount("/performance");
    await screen.findByRole("link", { name: person.display_name });
    await userEvent.selectOptions(screen.getByLabelText("Period"), "90");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("days=90"), expect.objectContaining({ credentials: "include" })));
    await userEvent.click(await screen.findByRole("link", { name: person.display_name }));
    // Codex R2 Important 3: every evaluation and feedback field the backend
    // actually sends, under its own label.
    expect(await screen.findByText(evaluation.what)).toBeInTheDocument();
    const evaluations = screen.getByRole("region", { name: "Evaluations" });
    for (const [label, value] of [["Period start", formatDate(evaluation.period_start)], ["Period end", formatDate(evaluation.period_end)], ["Grade", evaluation.grade], ["Composite score", String(evaluation.composite_score)], ["What", evaluation.what], ["How", evaluation.how], ["Why", evaluation.why]]) {
      expect(within(evaluations).getByText(label)).toBeInTheDocument();
      expect(within(evaluations).getByText(value)).toBeInTheDocument();
    }
    const feedbackSection = screen.getByRole("region", { name: "Feedback" });
    for (const [label, value] of [["Date", formatDate(feedbackRow.feedback_date)], ["Note", feedbackRow.note], ["Source", feedbackRow.source], ["Grade adjustment", String(feedbackRow.grade_adjustment)]]) {
      expect(within(feedbackSection).getByText(label)).toBeInTheDocument();
      expect(within(feedbackSection).getByText(value)).toBeInTheDocument();
    }
    // The summary is flat on the detail payload, not nested under `person`.
    const summary = screen.getByRole("region", { name: "Person" });
    expect(summary).toHaveTextContent(person.display_name);
    expect(summary).toHaveTextContent(person.slug);
    expect(within(summary).getByText("Latest rating")).toBeInTheDocument();
    expect(screen.queryByText("Record details are unavailable.")).toBeNull();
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
    // GET /people/{person_id} returns the profile flat with an `activity_counts`
    // object keyed evaluations / feedback / reports / attendance.
    expect(await screen.findByRole("region", { name: "Activity counts" })).toHaveTextContent("Evaluations4Feedback6Reports8Attendance18");
    expect(screen.getByRole("region", { name: "Profile" })).toHaveTextContent(person.slug);
  });
  it("renders server permission matrix and inspects a user", async () => {
    mount("/administration");
    expect(await screen.findByRole("table", { name: "Role and area permissions" })).toHaveTextContent("Read and write");
    await userEvent.click(await screen.findByRole("button", { name: "Synthetic User" }));
    expect(await screen.findByRole("region", { name: "User details" })).toBeInTheDocument();
    expect(await screen.findByText("Password change required")).toBeInTheDocument();
  });
  it.each([403, 404])("conceals administration records when the inspected user answers %i", async code => {
    mount("/administration");
    await screen.findByRole("button", { name: "Synthetic User" }); status = code;
    await userEvent.click(screen.getByRole("button", { name: "Synthetic User" }));
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    // A denial on any primary read conceals every cached record on the page.
    expect(screen.queryByText("Synthetic User")).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(document.body.textContent).not.toMatch(/403|forbidden|unavailable/i);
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
    expect((await screen.findAllByText("Data is unavailable.")).length).toBeGreaterThan(0);
    expect((await screen.findAllByRole("button", { name: "Retry" })).length).toBeGreaterThan(0);
    expect(screen.queryByRole("table")).toBeNull();
  });
  it.each(["manager", "viewer"] as const)("omits the user count tile a %s may not see", async role => {
    // GET /home gates summary.users_total on the administration capability, so
    // a manager or viewer receives null. Never invent a number for it — and
    // from W4 (QA 2) never show them the tile at all: an em dash read as "your
    // user count is missing" rather than "this is not yours to see".
    setUser(role);
    payloads["/home"] = { role, areas: state.user!.areas, summary: { active_people: 12, pending_attendance_followups: 2, recent_reports_7d: 8, users_total: null }, needs_attention: [] };
    mount("/");
    expect(await screen.findByText("12")).toBeInTheDocument();
    expect(screen.queryByText("Users")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Data is unavailable|could not be read/i);
  });
});

/**
 * Codex R1 Important 1: a refetch or invalidation that comes back 403/404 after
 * a successful load must conceal every cached record and render the generic
 * not-found page, never stale rows beside an error banner.
 */
describe("server denial after a successful load", () => {
  const cases = Object.keys(marker).flatMap(path => [403, 404].map(code => [path, code] as const));
  it.each(cases)("conceals cached %s records when a refetch answers %i", async (path, code) => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = code;
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.queryByText(marker[path])).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Synthetic|403|forbidden|unavailable/i);
  });
});

/**
 * Codex R2 Important 1: concealment may not depend on the denial still being the
 * *latest* answer. React Query keeps the last successful payload through every
 * later failure, so 200 -> 403/404 -> 503 would otherwise drop the pre-denial
 * records back onto the page beside "Data is unavailable". They stay buried
 * until an authorized 200 answers again.
 */
describe("a third answer after a denial", () => {
  const cases = Object.keys(marker).flatMap(path => [403, 404].map(code => [path, code] as const));
  it.each(cases)("keeps pre-denial %s records buried when %i is followed by 503", async (path, code) => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = code;
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    status = 503;
    await act(async () => { await client.invalidateQueries(); });
    expect((await screen.findAllByText("Data is unavailable. Try again later.")).length).toBeGreaterThan(0);
    expect(screen.queryByText(marker[path])).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Synthetic|403|forbidden/i);
  });
  it.each(cases)("restores %s records when an authorized 200 follows the %i", async (path, code) => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = code;
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    status = 200;
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Page not found|unavailable/i);
  });
});

/**
 * The sentinel is written per cache key, but one page reads an area through
 * several keys at once — Administration's overview, user table and user detail;
 * Performance's and People's per-filter lists. A denial has to bury the
 * siblings too, or the refused records come back from the neighbouring key the
 * moment the denial stops being the server's latest answer, or the moment the
 * visitor switches a filter back.
 */
describe("a denial buries its sibling cache keys", () => {
  /** The inspected-user read alone: `includes` matches the key element exactly,
   * so the user *table*'s "users" is left answering 200. */
  const detailOnly = { predicate: (query: Query) => query.queryKey.includes("user") };
  it.each([403, 404])("keeps the administration siblings buried when only the inspected user answers %i then 503", async code => {
    const { client } = mount("/administration");
    await userEvent.click(await screen.findByRole("button", { name: "Synthetic User" }));
    expect(await screen.findByText("Password change required")).toBeInTheDocument();
    statusFor["/administration/users/81"] = code;
    await act(async () => { await client.refetchQueries(detailOnly); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    // The overview and the user table answered 200 and are never re-asked here,
    // so only the burial keeps their records off the page once the denial stops
    // being the last word on the detail read.
    statusFor["/administration/users/81"] = 503;
    await act(async () => { await client.refetchQueries(detailOnly); });
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.queryByText("Synthetic User")).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    // With both siblings freshly authorized again, the still-concealed detail
    // read leaves the page the unavailable state and nothing else.
    await act(async () => { await client.invalidateQueries(); });
    expect((await screen.findAllByText("Data is unavailable. Try again later.")).length).toBeGreaterThan(0);
    expect(screen.queryByText("Synthetic User")).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Synthetic|403|forbidden/i);
  });
  it.each([403, 404])("buries the other performance period when the open one answers %i then 503", async code => {
    const { client } = mount("/performance", 60_000);
    expect(await screen.findByRole("link", { name: person.display_name })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Period"), "90");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("days=90"), expect.anything()));
    status = code;
    await act(async () => { await client.refetchQueries({ type: "active" }); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    status = 503;
    await act(async () => { await client.refetchQueries({ type: "active" }); });
    expect((await screen.findAllByText("Data is unavailable. Try again later.")).length).toBeGreaterThan(0);
    // The 30-day rows loaded before the denial live under their own cache key.
    // Switching back may not put them back on screen.
    await userEvent.selectOptions(screen.getByLabelText("Period"), "30");
    expect(screen.queryByText(person.display_name)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    await waitFor(() => expect(document.body.textContent).toMatch(/Page not found|Data is unavailable/));
    expect(screen.queryByText(person.display_name)).toBeNull();
  });
  it.each([403, 404])("buries the full people directory when active-only answers %i then 503", async code => {
    const { client } = mount("/people", 60_000);
    expect(await screen.findByRole("link", { name: person.display_name })).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Active only"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("active_only=true"), expect.anything()));
    status = code;
    await act(async () => { await client.refetchQueries({ type: "active" }); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    status = 503;
    await act(async () => { await client.refetchQueries({ type: "active" }); });
    expect((await screen.findAllByText("Data is unavailable. Try again later.")).length).toBeGreaterThan(0);
    await userEvent.click(screen.getByLabelText("Active only"));
    expect(screen.queryByText(person.display_name)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    await waitFor(() => expect(document.body.textContent).toMatch(/Page not found|Data is unavailable/));
    expect(screen.queryByText(person.display_name)).toBeNull();
  });
});

/**
 * Codex R3 Important: 401 is not a denial of one area but the end of the session
 * every cached read was made under. The records go the moment it arrives, the
 * provider is asked to reconcile, and only a fresh authorized 200 brings them
 * back — on every protected route.
 */
describe("session expiry after a successful load", () => {
  it.each(Object.keys(marker))("buries cached %s records and reconciles when a refetch answers 401", async path => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = 401;
    await act(async () => { await client.invalidateQueries(); });
    await waitFor(() => expect(screen.queryByText(marker[path])).toBeNull());
    expect(screen.queryByRole("table")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Synthetic|401|403|forbidden/i);
    // One ask for every page, however many reads the page makes at once.
    expect(state.refreshSession).toHaveBeenCalledTimes(1);
  });

  it.each(Object.keys(marker))("keeps pre-401 %s records buried when a 503 follows", async path => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = 401;
    await act(async () => { await client.invalidateQueries(); });
    await waitFor(() => expect(screen.queryByText(marker[path])).toBeNull());
    status = 503;
    await act(async () => { await client.invalidateQueries(); });
    expect((await screen.findAllByText("Data is unavailable. Try again later.")).length).toBeGreaterThan(0);
    expect(screen.queryByText(marker[path])).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it.each(Object.keys(marker))("restores %s records only on a fresh authorized 200", async path => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = 401;
    await act(async () => { await client.invalidateQueries(); });
    await waitFor(() => expect(screen.queryByText(marker[path])).toBeNull());
    status = 200;
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Page not found|unavailable/i);
  });

  it("buries every area a 401 reaches, not only the refused one", async () => {
    const { client } = mount("/people", 60_000);
    expect(await screen.findByRole("link", { name: person.display_name })).toBeInTheDocument();
    const navLink = (name: string) =>
      within(screen.getByRole("navigation", { name: "Primary" })).getByRole("link", { name });
    await userEvent.click(navLink("Performance"));
    expect(await screen.findByRole("link", { name: person.display_name })).toBeInTheDocument();
    // Only the Performance read is refused; the People rows are cached under
    // their own area and were never re-asked.
    status = 401;
    await act(async () => { await client.refetchQueries({ type: "active" }); });
    await waitFor(() => expect(screen.queryByRole("table")).toBeNull());
    status = 503;
    await userEvent.click(navLink("People"));
    expect(screen.queryByText(person.display_name)).toBeNull();
    await waitFor(() => expect(document.body.textContent).toMatch(/Page not found|Data is unavailable/));
    expect(screen.queryByText(person.display_name)).toBeNull();
  });

  it("asks for one session check per authorized load, however many 401s follow", async () => {
    const { client } = mount("/people");
    expect(await screen.findByRole("link", { name: person.display_name })).toBeInTheDocument();
    status = 401;
    for (let attempt = 0; attempt < 4; attempt += 1) {
      await act(async () => { await client.invalidateQueries(); });
    }
    // Reconciling closes the auth gate, which remounts the page and re-asks the
    // read: asking again on every 401 is the cycle this bound exists to stop.
    expect(state.refreshSession).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(person.display_name)).toBeNull();
    // An authorized 200 proves the session is good again and restores the budget.
    status = 200;
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByText(person.display_name)).toBeInTheDocument();
    status = 401;
    await act(async () => { await client.invalidateQueries(); });
    await waitFor(() => expect(screen.queryByText(person.display_name)).toBeNull());
    expect(state.refreshSession).toHaveBeenCalledTimes(2);
  });

  it("keeps the records buried when the reconciliation unmounts the page mid-401", async () => {
    const { client } = mount("/people", 60_000);
    expect(await screen.findByText(person.display_name)).toBeInTheDocument();
    // What the real provider does: the ask closes the auth gate, and the closed
    // gate unmounts the page while this read is still in flight. React Query
    // cancels a query whose last observer leaves by *reverting* it to the state
    // it held before the fetch — pre-401 records and all.
    state.refreshSession.mockImplementation(async () => { cleanup(); return null; });
    status = 401;
    await act(async () => { await client.invalidateQueries(); });
    expect(state.refreshSession).toHaveBeenCalledTimes(1);
    const cached = client.getQueryCache().getAll().map(q => JSON.stringify(q.state.data ?? null)).join(" ");
    expect(cached).not.toContain(person.display_name);
    expect(cached).toContain("w3Concealed");
  });

  it("holds the bound when a sibling read answers 200 beside the refused one", async () => {
    const { client } = mount("/administration");
    expect(await screen.findByText(platformUser.display_name)).toBeInTheDocument();
    // Administration reads the overview and the user table at once. Only the
    // table is refused: under the real provider every reconciliation closes the
    // gate, remounts this page and re-asks both reads, so an authorized 200
    // from the overview may not hand the budget back to the refused table.
    statusFor = { "/administration/users": 401 };
    for (let attempt = 0; attempt < 4; attempt += 1) {
      await act(async () => { await client.invalidateQueries(); });
    }
    expect(state.refreshSession).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(platformUser.display_name)).toBeNull();
    // A 200 from the read that was refused is what proves the expiry is over.
    statusFor = {};
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByText(platformUser.display_name)).toBeInTheDocument();
    statusFor = { "/administration/users": 401 };
    await act(async () => { await client.invalidateQueries(); });
    await waitFor(() => expect(screen.queryByText(platformUser.display_name)).toBeNull());
    expect(state.refreshSession).toHaveBeenCalledTimes(2);
  });
});

/**
 * Codex Sigma Check: a 401, 403 or 404 is a complete answer by the time the
 * status line lands, so the records it refuses may not stay on screen for as
 * long as the body behind it takes to arrive — which, for a hung proxy or a
 * half-closed connection, is never. The burial, the generic not-found page and
 * the bounded session recheck all run off the status alone, and the body nobody
 * read is released rather than left holding the response open.
 */
describe("a refusal whose body never arrives", () => {
  const cases = Object.keys(marker).flatMap(path => [403, 404].map(code => [path, code] as const));
  it.each(cases)("conceals cached %s records when a refetch answers a bodiless %i", async (path, code) => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = code; stalledStatuses = new Set([code]);
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.queryByText(marker[path])).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Synthetic|403|forbidden|unavailable/i);
    expect(bodiesHeld).toBe(0);
  });
  it.each(Object.keys(marker))("buries cached %s records and reconciles on a bodiless 401", async path => {
    const { client } = mount(path);
    expect(await screen.findByText(marker[path])).toBeInTheDocument();
    status = 401; stalledStatuses = new Set([401]);
    await act(async () => { await client.invalidateQueries(); });
    await waitFor(() => expect(screen.queryByText(marker[path])).toBeNull());
    expect(screen.queryByRole("table")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Synthetic|401|403|forbidden/i);
    expect(state.refreshSession).toHaveBeenCalledTimes(1);
    expect(bodiesHeld).toBe(0);
  });
  it("keeps the records a bodiless 403 buried when a 503 follows", async () => {
    // The burial written off the status line is the same burial: a later answer
    // moves the page to the unavailable state without digging the records up.
    const { client } = mount("/administration");
    expect(await screen.findByText(platformUser.display_name)).toBeInTheDocument();
    status = 403; stalledStatuses = new Set([403]);
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    status = 503; stalledStatuses = new Set();
    await act(async () => { await client.invalidateQueries(); });
    expect((await screen.findAllByText("Data is unavailable. Try again later.")).length).toBeGreaterThan(0);
    expect(screen.queryByText(platformUser.display_name)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });
  it("buries the records a bodiless 401 refused across every area", async () => {
    // A 401 is session-wide: the burial a stalled body would have delayed still
    // reaches the keys the refused read does not belong to.
    const { client } = mount("/administration");
    expect(await screen.findByText(platformUser.display_name)).toBeInTheDocument();
    await act(async () => { await client.refetchQueries({ type: "active" }); });
    statusFor = { "/administration/users": 401 }; stalledStatuses = new Set([401]);
    await act(async () => { await client.refetchQueries({ type: "active" }); });
    await waitFor(() => expect(screen.queryByText(platformUser.display_name)).toBeNull());
    // The overview answered 200 beside the refusal; its records go too.
    expect(screen.queryByText("15")).toBeNull();
    expect(state.refreshSession).toHaveBeenCalledTimes(1);
    expect(bodiesHeld).toBe(0);
  });
});

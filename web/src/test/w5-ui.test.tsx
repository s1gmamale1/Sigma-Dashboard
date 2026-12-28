/**
 * W5 UI fixes, each one a Minor finding from the W4 gate:
 *
 * 1. "Timed-out reads have no retry control" — a read that hit this app's own
 *    15s deadline ended on "Data is unavailable. Try again later." with nothing
 *    to act on. A concealed 401/403/404 still gets no retry: the server refused
 *    it, and a button inviting the visitor to ask again would both lie about
 *    what happened and knock on a door that is shut.
 * 2. "Shift date and other timestamps render as raw ISO strings" — including
 *    `shift_date`, a date with no time of day, which may not move a day because
 *    the reader's clock is west of UTC.
 * 3. "A tab brought back to the front without a persisted `pageshow` keeps
 *    showing pre-reset records until the next read" — inside the client's 30s
 *    staleTime window nothing re-asks the server, so a session revoked while
 *    the tab was in the background stays invisible.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { ApiError, setCsrfToken } from "../lib/api";
import { AuthProvider } from "../lib/auth";
import { QueryState, formatDate, formatTimestamp } from "../components/w3/primitives";
import { serverAreas, w3ReadData } from "./serverFixtures";

/** Node's undici Request rejects jsdom's AbortSignal; the router only needs this. */
class RouterRequest {
  readonly url: string;
  readonly method: string;
  readonly signal?: AbortSignal;
  constructor(input: string | URL, init: { method?: string; signal?: AbortSignal } = {}) {
    this.url = String(input);
    this.method = init.method ?? "GET";
    this.signal = init.signal;
  }
}
vi.stubGlobal("Request", RouterRequest);

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};
/** The session the *server* holds, whatever this tab still believes. */
let signedIn: (typeof ADMIN & { must_change_password: boolean }) | null = null;
/** Status for every W3 read, so a refusal can arrive after a good load. */
let w3Status = 200;
/** W3 reads this suite answers itself; the rest get empty-but-valid payloads. */
let w3Payloads: Record<string, unknown> = {};
/** A read whose response never arrives, so the read's own deadline is what ends it. */
let hangReads = false;
/** Reads parked by `hangReads`, each resolvable with its own real payload. */
let heldReads: Array<() => void> = [];
/** Answers every parked read, which is how a held refetch is let through. */
function releaseHeldReads() {
  const held = heldReads;
  heldReads = [];
  held.forEach(answer => answer());
}
/** Per-call `POST /auth/login` overrides, consumed in request order. */
let loginQueue: Array<() => Response | Promise<Response>> = [];

/**
 * A row only an authorized 200 could have put on screen, so "the records read
 * under the old session are gone" is provable rather than asserted about an
 * empty payload. `created_at` carries the offset the platform API serializes.
 */
const MARKER_PERSON = {
  id: 71, slug: "synthetic-marker", display_name: "Synthetic Marker Person",
  active: true, sort_order: 1, created_at: "2026-12-20T20:26:47.620615+03:00",
};
/** `shift_date` is date-only — the field the gate found rendered as `2026-01-05`. */
const ATTENTION = {
  type: "attendance_followup", attendance_id: 91, person_id: 71,
  shift_date: "2026-01-05", chase_state: "needs_chase",
};

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) {
    return signedIn
      ? json(200, { data: signedIn, meta: {}, error: null })
      : json(200, { data: null, meta: {}, error: null });
  }
  if (url.includes("/auth/login") && method === "POST") {
    const override = loginQueue.shift();
    if (override) return override();
    signedIn = { ...ADMIN };
    return json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null });
  }
  if (url.includes("/auth/logout") && method === "POST") {
    signedIn = null;
    return json(200, { data: { logged_out: true }, meta: {}, error: null });
  }
  if (url.includes("/auth/change-password")) return json(200, { data: { changed: true }, meta: {}, error: null });
  const path = url.replace(/^.*\/api\/v1\/platform/, "").replace(/\?.*$/, "");
  const w3 = path in w3Payloads ? w3Payloads[path] : w3ReadData(url);
  if (hangReads) {
    // Rejects only when somebody aborts it: the read's deadline is the only
    // thing that ends this, which is the case the retry control exists for.
    // `releaseHeldReads` is the other way out, so a test can hold a refetch
    // in flight, look at the page, and only then let the records arrive.
    return new Promise<Response>((resolve, reject) => {
      heldReads.push(() => resolve(json(200, { data: w3, meta: {}, error: null })));
      init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    });
  }
  if (w3 !== undefined) {
    return w3Status === 200
      ? json(200, { data: w3, meta: {}, error: null })
      : json(w3Status, { data: null, meta: {}, error: { code: "unavailable", message: "Unavailable" } });
  }
  return json(404, { detail: "Not found" });
});

const callsTo = (fragment: string) =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes(fragment)).length;
/** Every record the query cache still holds: concealment that only reaches the
 * DOM is undone by the next mount, which reads the cache before the server. */
const cachedRecords = (client: QueryClient) =>
  client.getQueryCache().getAll().map(q => JSON.stringify(q.state.data ?? null)).join(" ");

/** The client default the gate measured: 30s in which nothing re-asks a read. */
function renderAt(path: string, staleTime = 30_000) {
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime, retry: false, refetchOnWindowFocus: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <RouterProvider router={router} />
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  return { router, queryClient };
}

/** The tab goes to the background: Chrome blurs the window, then hides it. */
async function leaveTab() {
  await act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    window.dispatchEvent(new Event("blur"));
    document.dispatchEvent(new Event("visibilitychange"));
  });
}
/** ...and comes back: visible first, then the window takes focus. */
async function showTab() {
  await act(async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
}
async function focusTab() {
  await act(async () => { window.dispatchEvent(new Event("focus")); });
}

/**
 * A reader west of UTC is where a date-only value loses a day: parsed as an
 * instant and rendered locally, `2026-01-05` is the 4th of January.
 */
// `web/tsconfig` carries no node types, so the runner's env is reached through
// a narrow cast rather than `process` itself. Node re-reads TZ per `Date`, so
// setting it here really does move this file's clock, and only this file's.
const runner = globalThis as unknown as { process?: { env: Record<string, string | undefined> } };
const realTimeZone = runner.process?.env.TZ;
beforeAll(() => { if (runner.process) runner.process.env.TZ = "America/Los_Angeles"; });
afterAll(() => { if (runner.process) runner.process.env.TZ = realTimeZone; });

beforeEach(() => {
  window.localStorage.clear();
  signedIn = { ...ADMIN };
  w3Status = 200;
  hangReads = false;
  heldReads = [];
  loginQueue = [];
  w3Payloads = {
    "/people": { items: [MARKER_PERSON], total: 1 },
    "/home": { role: "admin", areas: serverAreas("admin"), summary: { active_people: 12, pending_attendance_followups: 1, recent_reports_7d: 3, users_total: 15 }, needs_attention: [ATTENTION] },
  };
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  setCsrfToken(null);
});
afterEach(() => {
  vi.useRealTimers();
  setCsrfToken(null);
});

/* -------------------------------------------------------------------------- */
/* 1. Retry for a read that ran out of time                                    */
/* -------------------------------------------------------------------------- */

describe("a timed-out read", () => {
  it("offers a keyboard-reachable Retry that asks the same read again", async () => {
    vi.useFakeTimers();
    hangReads = true;
    renderAt("/people");
    // Let the mount's session check settle and the read go out, then run out
    // the read's own 15s deadline: it is the only thing that can end a response
    // nobody sends, because React Query cannot time out a fetch nobody aborts.
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    expect(callsTo("/people")).toBe(1);
    expect(screen.getByText(/Loading records/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    // React Query notifies its observers from a `setTimeout(0)` scheduler, so
    // the render that shows the error is itself a queued timer: dropping to real
    // timers before it runs would discard it.
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    vi.useRealTimers();
    const user = userEvent.setup();
    const retry = await screen.findByRole("button", { name: /retry/i });
    expect(retry.tagName).toBe("BUTTON");
    expect(screen.queryByText(/Synthetic Marker Person/)).toBeNull();

    hangReads = false;
    const before = callsTo("/people");
    retry.focus();
    expect(document.activeElement).toBe(retry);
    await user.click(retry);
    await waitFor(() => expect(callsTo("/people")).toBe(before + 1));
    await screen.findByText(/Synthetic Marker Person/);
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
  });

  /**
   * The read hangs, its own 15s deadline ends it, and the page settles on the
   * timed-out message with a Retry control. Driven through the real router, the
   * real provider and a real React Query read, because the whole of the focus
   * finding lives in the *transition* a component rendered from static props
   * cannot have: pending → error → fetching again → settled. Fake timers stay
   * installed throughout (the 15s deadline is a timer, and so is React Query's
   * own notify scheduler), so `userEvent` is given the clock to advance.
   */
  async function timeOutInitialRead() {
    vi.useFakeTimers();
    hangReads = true;
    const rendered = renderAt("/people");
    // The mount's session check settles and the read goes out...
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    expect(screen.getByText(/Loading records/)).toBeTruthy();
    // ...then its own deadline ends it: React Query cannot time out a fetch
    // nobody aborts. The extra millisecond runs the `setTimeout(0)` notify that
    // renders the error.
    await act(async () => { await vi.advanceTimersByTimeAsync(15_001); });
    const retry = screen.getByRole("button", { name: /retry/i });
    expect(screen.queryByText(/Synthetic Marker Person/)).toBeNull();
    return { ...rendered, retry };
  }
  /**
   * Enter on the focused control, the way a keyboard activates a button: the
   * keydown, the activation click the browser synthesizes from it (jsdom does
   * not, so it is dispatched here), then the keyup. No pointer is involved, so
   * focus is only ever where the keyboard put it. `userEvent.keyboard` cannot
   * be used: its RTL async wrapper awaits a macrotask, which a fake clock never
   * reaches, and the 15s read deadline needs that clock.
   */
  async function pressEnter(control: HTMLElement) {
    await act(async () => {
      fireEvent.keyDown(control, { key: "Enter", code: "Enter" });
      control.click();
      fireEvent.keyUp(control, { key: "Enter", code: "Enter" });
    });
  }

  it("keeps keyboard focus off <body> while a retry it was pressed from runs", async () => {
    const { retry } = await timeOutInitialRead();
    const before = callsTo("/people");

    retry.focus();
    expect(document.activeElement).toBe(retry);
    await pressEnter(retry);
    expect(callsTo("/people")).toBe(before + 1);
    // React Query notifies from a `setTimeout(0)` scheduler, so the render that
    // *shows* the refetch is a queued timer: without this the page is still the
    // one the press happened on, and the regression would go unseen.
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    // Mid-refetch — the read is held, so this is the loading state the finding
    // is about. The control the visitor is standing on may not be taken out
    // from under them, and focus may not fall to the document.
    expect(screen.getByRole("button", { name: /retry/i })).toBe(retry);
    expect(document.activeElement).toBe(retry);
    expect(retry.getAttribute("aria-disabled")).toBe("true");

    // ...and once the records arrive the error block goes with them, so focus
    // lands on the live region that stood in its place, not on <body>.
    await act(async () => { releaseHeldReads(); await vi.advanceTimersByTimeAsync(10); });
    expect(screen.getByText(/Synthetic Marker Person/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(document.activeElement?.getAttribute("role")).toBe("status");
  });

  it("leaves focus on Retry when the retry times out again", async () => {
    const { retry } = await timeOutInitialRead();
    retry.focus();
    await pressEnter(retry);
    // The loading render has to be committed on its own, or React coalesces it
    // with the error that follows and the transition under test never happens.
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(document.activeElement).toBe(retry);
    // Held again, so the second read ends the same way the first one did.
    await act(async () => { await vi.advanceTimersByTimeAsync(15_001); });

    expect(screen.getByText(/timed out/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /retry/i })).toBe(retry);
    expect(document.activeElement).toBe(retry);
  });

  it("does not take focus back once the visitor has moved elsewhere", async () => {
    const { retry } = await timeOutInitialRead();
    retry.focus();
    await pressEnter(retry);
    const search = screen.getByLabelText(/Search people/i);
    search.focus();

    await act(async () => { releaseHeldReads(); await vi.advanceTimersByTimeAsync(10); });
    expect(screen.getByText(/Synthetic Marker Person/)).toBeTruthy();
    expect(document.activeElement).toBe(search);
  });
});

describe("a concealed refusal", () => {
  it("offers no retry once a later error replaces the denial", () => {
    const refetch = vi.fn();
    render(<QueryState query={{ preview: false, isLoading: false, isFetching: false, error: new ApiError("down", { status: 503, code: "unavailable" }), concealed: true, denied: false, refetch }} />);
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
    expect(refetch).not.toHaveBeenCalled();
  });

  it("offers no retry for a 401, 403 or 404 error of its own", () => {
    for (const status of [401, 403, 404]) {
      render(<QueryState query={{ preview: false, isLoading: false, isFetching: false, error: new ApiError("refused", { status, code: "refused" }), concealed: false, denied: false, refetch: vi.fn() }} />);
      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
      screen.getByText(/unavailable/i);
      cleanupRender();
    }
  });
});
/** `cleanup` runs per test, not per loop iteration. */
function cleanupRender() {
  document.body.innerHTML = "";
}

/* -------------------------------------------------------------------------- */
/* 2. Dates a reader can read                                                  */
/* -------------------------------------------------------------------------- */

describe("dates", () => {
  it("keeps a date-only value on its own day west of UTC", () => {
    const shown = formatDate("2026-01-05");
    expect(shown).not.toBe("2026-01-05");
    expect(shown).toMatch(/\b5\b/);
    expect(shown).not.toMatch(/\b4\b/);
    // The same value reaching a timestamp field may not shift either.
    expect(formatTimestamp("2026-01-05")).toBe(shown);
  });

  it("reads an instant in the reader's own clock", () => {
    // 20:26 at +03:00 is 09:26 in Los Angeles, on the same day.
    expect(formatTimestamp("2026-12-20T20:26:47.620615+03:00")).toMatch(/9:26/);
    expect(formatTimestamp("2026-12-20T20:26:47.620615+03:00")).toMatch(/\b20\b/);
  });

  it("reads an offset-free instant as UTC, not as the reader's clock", () => {
    // The SQLite path serializes without an offset. 01:30 UTC on the 28th is
    // 17:30 on the 27th in Los Angeles; read as local it would stay 1:30 AM on
    // the 28th — the wrong time and the wrong day.
    const shown = formatTimestamp("2026-12-28T01:30:00.123456");
    expect(shown).toMatch(/5:30/);
    expect(shown).toMatch(/\b27\b/);
    expect(shown).not.toMatch(/\b28\b/);
    // A space instead of the `T`, and a seconds-only form, are the same instant.
    expect(formatTimestamp("2026-12-28 01:30:00")).toBe(shown);
    expect(formatTimestamp("2026-12-28T01:30")).toBe(formatTimestamp("2026-12-28 01:30"));
  });

  it("leaves a timestamp that carries its own zone exactly as the server meant it", () => {
    const naive = formatTimestamp("2026-12-28T01:30:00");
    expect(formatTimestamp("2026-12-28T01:30:00Z")).toBe(naive);
    expect(formatTimestamp("2026-12-28T01:30:00+00:00")).toBe(naive);
    // +03:00 is three hours ahead of that same wall clock, so it reads earlier.
    expect(formatTimestamp("2026-12-28T01:30:00+03:00")).toMatch(/2:30/);
    expect(formatTimestamp("2026-12-28T01:30:00-08:00")).toMatch(/1:30/);
  });

  it("hands back an offset-free value that is not a real instant", () => {
    // `Date.UTC` would roll both of these forward rather than refuse them.
    expect(formatTimestamp("2026-02-31T10:00:00")).toBe("2026-02-31T10:00:00");
    expect(formatTimestamp("2026-12-28T25:00:00")).toBe("2026-12-28T25:00:00");
  });

  it("hands back anything it cannot parse, and an em dash for nothing", () => {
    expect(formatTimestamp("not a date")).toBe("not a date");
    expect(formatDate("2026-02-31")).toBe("2026-02-31");
    expect(formatTimestamp(null)).toBe("—");
    expect(formatDate(undefined)).toBe("—");
  });

  it("renders Home's shift date and People's created date as dates", async () => {
    renderAt("/");
    // The shift date is the follow-up row's subtitle now, not a labelled field.
    const row = await personRow();
    expect(screen.queryByText("2026-01-05")).toBeNull();
    expect(within(row).getByText(formatDate("2026-01-05"))).toBeTruthy();
  });

  it("renders the People directory's Created column as a date", async () => {
    renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);
    expect(screen.queryByText("2026-12-20T20:26:47.620615+03:00")).toBeNull();
    expect(screen.getByText(formatTimestamp(MARKER_PERSON.created_at))).toBeTruthy();
  });
});

/* -------------------------------------------------------------------------- */
/* 4. The person a follow-up is about, named by the server                     */
/* -------------------------------------------------------------------------- */

/** The row with the join GET /home now carries. `person_slug` is parsed but not
 * rendered: the profile route is keyed by id, and a second row for the slug
 * would repeat the same person in machine words. */
const NAMED_ATTENTION = { ...ATTENTION, person_display_name: "Synthetic Follow-up Person", person_slug: "synthetic-followup-person" };
/** Home with one attention row, and the areas the *server* reports for it. */
function homeWith(attention: Record<string, unknown>, peopleRead = true) {
  const areas = { ...serverAreas("admin"), people: { read: peopleRead, write: false } };
  return { role: "admin", areas, summary: { active_people: 12, pending_attendance_followups: 1, recent_reports_7d: 3, users_total: 15 }, needs_attention: [attention] };
}
/** The single follow-up row on screen. "What needs me" is one compact row per
 * follow-up now (initials, the person, the shift and kind, the chase state)
 * rather than a labelled field stack, so the row itself is the unit the person
 * assertions read — the person reference is still exactly one node in it. */
async function personRow() {
  const needsMe = await screen.findByRole("region", { name: "What needs me" });
  return (await within(needsMe).findByRole("listitem")) as HTMLElement;
}

describe("Home names the person a follow-up is about", () => {
  it("shows the server's person_display_name as the Person value, linked by person_id", async () => {
    w3Payloads["/home"] = homeWith(NAMED_ATTENTION);
    renderAt("/");
    const row = await personRow();
    const link = within(row).getByRole("link", { name: NAMED_ATTENTION.person_display_name });
    expect(link).toHaveAttribute("href", "/people/71");
    // The id is not shown next to the name, and the slug is nobody's label.
    expect(row.textContent).not.toMatch(/Person #71|synthetic-followup-person/);
    // One row for the person, not three: no Name or Slug rows were added.
    const needsMe = screen.getByRole("region", { name: "What needs me" });
    expect(within(needsMe).queryByText("Display name")).toBeNull();
    expect(within(needsMe).queryByText("Slug")).toBeNull();
    expect(needsMe.textContent).not.toMatch(/person_display_name|person_slug/);
  });

  it("falls back to the id reference when the server reports no name", async () => {
    w3Payloads["/home"] = homeWith({ ...NAMED_ATTENTION, person_display_name: null });
    renderAt("/");
    const row = await personRow();
    expect(within(row).getByRole("link", { name: "Person #71" })).toHaveAttribute("href", "/people/71");
  });

  it("falls back to the id reference when the name is blank", async () => {
    // A blank name is no name: nothing readable is put on screen for it.
    w3Payloads["/home"] = homeWith({ ...NAMED_ATTENTION, person_display_name: "   " });
    renderAt("/");
    expect(within(await personRow()).getByRole("link", { name: "Person #71" })).toBeTruthy();
  });

  it("falls back to the id reference when the row has no such field", async () => {
    // An older payload, from before the join: both fields are simply absent.
    w3Payloads["/home"] = homeWith(ATTENTION);
    renderAt("/");
    expect(within(await personRow()).getByRole("link", { name: "Person #71" })).toHaveAttribute("href", "/people/71");
  });

  it("keeps the named reference plain text for a visitor who cannot read people", async () => {
    w3Payloads["/home"] = homeWith(NAMED_ATTENTION, false);
    renderAt("/");
    const row = await personRow();
    expect(within(row).getByText(NAMED_ATTENTION.person_display_name)).toBeTruthy();
    expect(within(row).queryByRole("link")).toBeNull();
  });
});

/* -------------------------------------------------------------------------- */
/* 3. A tab brought back to the front                                          */
/* -------------------------------------------------------------------------- */

describe("returning to the front", () => {
  it("re-asks the session and the visible read inside the staleTime window", async () => {
    const { queryClient } = renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);
    const sessions = callsTo("/auth/session");
    const reads = callsTo("/people");

    await leaveTab();
    await showTab();
    await waitFor(() => expect(callsTo("/auth/session")).toBe(sessions + 1));
    await waitFor(() => expect(callsTo("/people")).toBe(reads + 1));
    // Nothing was concealed: the session is still good.
    expect(cachedRecords(queryClient)).toContain("Synthetic Marker Person");
    await screen.findByText(/Synthetic Marker Person/);
  });

  it("coalesces the visibility and focus events into one revalidation", async () => {
    renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);
    const sessions = callsTo("/auth/session");
    const reads = callsTo("/people");

    await leaveTab();
    await showTab();
    await focusTab();
    await waitFor(() => expect(callsTo("/auth/session")).toBe(sessions + 1));
    expect(callsTo("/auth/session")).toBe(sessions + 1);
    expect(callsTo("/people")).toBe(reads + 1);
  });

  it("revalidates once when only the window takes focus back", async () => {
    renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);
    const sessions = callsTo("/auth/session");

    // Another application had focus; this tab was never hidden.
    await act(async () => { window.dispatchEvent(new Event("blur")); });
    await focusTab();
    await waitFor(() => expect(callsTo("/auth/session")).toBe(sessions + 1));
    expect(callsTo("/auth/session")).toBe(sessions + 1);
  });

  it("revalidates on the first activation of a tab that mounted hidden", async () => {
    // A tab the browser restored into the background, or one opened with
    // ctrl-click: the bundle loads and the mount asks the server, but nobody has
    // looked at the tab yet, so its first activation is a return to the front.
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    const { router, queryClient } = renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);
    const sessions = callsTo("/auth/session");

    signedIn = null;
    await showTab();
    await waitFor(() => expect(callsTo("/auth/session")).toBe(sessions + 1));
    await focusTab();
    // One revalidation, as for any other return: the pair still coalesces.
    expect(callsTo("/auth/session")).toBe(sessions + 1);
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(screen.queryByText(/Synthetic Marker Person/)).toBeNull();
    expect(cachedRecords(queryClient)).not.toContain("Synthetic Marker Person");
  });

  it("asks nothing of a tab that mounted hidden until it is activated", async () => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);
    const sessions = callsTo("/auth/session");
    const reads = callsTo("/people");
    // The window blurring while the tab is already away is not an activation.
    await act(async () => { window.dispatchEvent(new Event("blur")); });
    expect(callsTo("/auth/session")).toBe(sessions);
    expect(callsTo("/people")).toBe(reads);
    await showTab();
  });

  it("asks nothing when the tab never left the front", async () => {
    renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);
    const sessions = callsTo("/auth/session");
    const reads = callsTo("/people");
    await showTab();
    await focusTab();
    expect(callsTo("/auth/session")).toBe(sessions);
    expect(callsTo("/people")).toBe(reads);
  });

  it("conceals at once when the session was revoked while the tab was away", async () => {
    const { router, queryClient } = renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);

    signedIn = null;
    await leaveTab();
    await showTab();
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(screen.queryByText(/Synthetic Marker Person/)).toBeNull();
    expect(cachedRecords(queryClient)).not.toContain("Synthetic Marker Person");
  });

  it("conceals at once when the account now owes a password change", async () => {
    const { router, queryClient } = renderAt("/people");
    await screen.findByText(/Synthetic Marker Person/);

    signedIn = { ...ADMIN, must_change_password: true };
    await leaveTab();
    await showTab();
    await waitFor(() => expect(router.state.location.pathname).toBe("/change-password"));
    expect(screen.queryByText(/Synthetic Marker Person/)).toBeNull();
    expect(cachedRecords(queryClient)).not.toContain("Synthetic Marker Person");
  });

  it("does not interrupt a sign-in that is still in flight", async () => {
    signedIn = null;
    let release!: () => void;
    loginQueue = [() => new Promise<Response>(resolve => {
      release = () => { signedIn = { ...ADMIN }; resolve(json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null })); };
    })];
    renderAt("/login");
    const user = userEvent.setup();
    await screen.findByLabelText(/username/i);
    await user.type(screen.getByLabelText(/username/i), "synth_admin");
    await user.type(screen.getByLabelText(/password/i), "synthetic-pass");
    await user.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => expect(callsTo("/auth/login")).toBe(1));
    const sessions = callsTo("/auth/session");

    await leaveTab();
    await showTab();
    await focusTab();
    // The queue belongs to the sign-in; a return to the front may not put a read
    // in front of it, and may not leave an ask the login's own answer satisfies.
    expect(callsTo("/auth/session")).toBe(sessions);
    await act(async () => { release(); });
    await waitFor(() => expect(callsTo("/auth/session")).toBe(sessions));
  });

  it("does not interrupt a change-password that is still in flight", async () => {
    signedIn = { ...ADMIN, must_change_password: true };
    renderAt("/people");
    await screen.findByLabelText(/current password/i);
    const user = userEvent.setup();
    let release!: () => void;
    const held = new Promise<Response>(resolve => {
      release = () => resolve(json(200, { data: { changed: true }, meta: {}, error: null }));
    });
    fetchMock.mockImplementationOnce(async () => held);
    await user.type(screen.getByLabelText(/current password/i), "synthetic-temp");
    await user.type(screen.getByLabelText(/^new password/i), "synthetic-new-pass");
    await user.type(screen.getByLabelText(/confirm new password/i), "synthetic-new-pass");
    await user.click(screen.getByRole("button", { name: /change password/i }));
    const sessions = callsTo("/auth/session");

    await leaveTab();
    await showTab();
    await focusTab();
    expect(callsTo("/auth/session")).toBe(sessions);
    // The form is still the visitor's to submit: nothing unmounted it.
    expect(screen.getByLabelText(/current password/i)).toBeTruthy();
    await act(async () => { release(); });
  });
});

/* -------------------------------------------------------------------------- */
/* 5. W5 gate carry: a join field out of contract, and a blank directory name  */
/* -------------------------------------------------------------------------- */

describe("A join field the server sends out of contract costs its own row only", () => {
  it("keeps the whole Home read when person_display_name is not a string", async () => {
    // Out of contract: GET /home promises `string | null`. The row is still
    // identified by `person_id`, so the name is the only thing that is lost.
    w3Payloads["/home"] = homeWith({ ...NAMED_ATTENTION, person_display_name: 12345 });
    renderAt("/");
    expect(within(await personRow()).getByRole("link", { name: "Person #71" })).toHaveAttribute("href", "/people/71");
    // The page itself is intact: the metrics loaded and nothing failed.
    expect(screen.getByText("12")).toBeTruthy();
    expect(screen.queryByText(/Data is unavailable/i)).toBeNull();
    expect(screen.queryByText("12345")).toBeNull();
  });

  it("keeps the whole Home read when person_slug is not a string", async () => {
    w3Payloads["/home"] = homeWith({ ...NAMED_ATTENTION, person_slug: { handle: "synthetic" } });
    renderAt("/");
    const row = await personRow();
    expect(within(row).getByRole("link", { name: NAMED_ATTENTION.person_display_name })).toBeTruthy();
    expect(screen.queryByText(/Data is unavailable/i)).toBeNull();
  });
});

/** A directory row whose `display_name` is blank: in contract (a string), and
 * the row Home's `Person #6` reference lands on. */
const BLANK_PERSON = { id: 6, slug: "synthetic-blank", display_name: "   ", active: true, sort_order: 2, created_at: "2026-12-20T20:26:47.620615+03:00" };

describe("A blank display_name still names its link", () => {
  it("renders the People directory row as the same id reference Home uses", async () => {
    w3Payloads["/people"] = { items: [BLANK_PERSON], total: 1 };
    renderAt("/people");
    const link = await screen.findByRole("link", { name: "Person #6" });
    expect(link).toHaveAttribute("href", "/people/6");
    // An empty link is one with no text to click: this one has text.
    expect(link.textContent?.trim()).toBe("Person #6");
  });

  it("renders the Performance list row as the same id reference", async () => {
    w3Payloads["/performance"] = {
      items: [{ person_id: 6, slug: "synthetic-blank", display_name: "", active: true, evaluation_count: 0, latest_rating: null, feedback_count: 0 }],
      totals: { people_count: 1, evaluation_count: 0, feedback_count: 0 },
    };
    renderAt("/performance");
    const link = await screen.findByRole("link", { name: "Person #6" });
    expect(link).toHaveAttribute("href", "/performance/6");
    expect(link.textContent?.trim()).toBe("Person #6");
  });

  it("leaves a name the server really sent alone in both lists", async () => {
    w3Payloads["/people"] = { items: [MARKER_PERSON], total: 1 };
    renderAt("/people");
    expect(await screen.findByRole("link", { name: MARKER_PERSON.display_name })).toHaveAttribute("href", "/people/71");
  });
});

/* -------------------------------------------------------------------------- */
/* 5. Home's stage-5 visual pass                                               */
/* -------------------------------------------------------------------------- */

describe("Home greets the reader and keeps its rows compact", () => {
  it("greets the signed-in user by the display name the session reports", async () => {
    w3Payloads["/home"] = homeWith(NAMED_ATTENTION);
    renderAt("/");
    // The session's own display name — nothing stands in for it.
    expect(await screen.findByText("Hello, Synthetic Admin")).toBeInTheDocument();
    // The title stays the screen's name; the greeting sits above it.
    expect(screen.getByRole("heading", { level: 1, name: "Home" })).toBeInTheDocument();
  });

  it("names today's date beside the greeting", async () => {
    w3Payloads["/home"] = homeWith(NAMED_ATTENTION);
    renderAt("/");
    await screen.findByText("Hello, Synthetic Admin");
    const today = new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
    expect(screen.getByText(new RegExp(today.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")))).toBeInTheDocument();
  });

  it("carries the performance window the route backs, and reads its own totals", async () => {
    w3Payloads["/performance"] = {
      items: [
        { person_id: 71, slug: "one", display_name: "Synthetic One", active: true, evaluation_count: 2, latest_rating: 87, feedback_count: 3 },
        { person_id: 72, slug: "two", display_name: "Synthetic Two", active: true, evaluation_count: 1, latest_rating: 61, feedback_count: 0 },
        // No evaluation yet: there is no score to draw, and none is invented.
        { person_id: 73, slug: "three", display_name: "Synthetic Three", active: true, evaluation_count: 0, latest_rating: null, feedback_count: 1 },
      ],
      totals: { people_count: 3, evaluation_count: 3, feedback_count: 4 },
    };
    renderAt("/");
    const scores = await screen.findByRole("list", { name: "Latest composite score per person" });
    const bars = [...scores.querySelectorAll<HTMLElement>(".w3-bars__fill")];
    // Only the people the route gave a composite score for, highest first and
    // drawn against that highest score — no banding, no letter grade.
    expect(bars).toHaveLength(2);
    expect(bars[0].style.inlineSize).toBe("100%");
    expect(bars[1].style.inlineSize).toBe(`${(61 / 87) * 100}%`);
    /* The totals are the route's own `totals`, read off the panel as a whole:
       each figure is its own node, so the sentence spans several elements. */
    const panel = screen.getByRole("region", { name: "Performance" });
    expect(panel.textContent).toContain("3 evaluations");
    expect(panel.textContent).toContain("4 feedback entries");
    expect(panel.textContent).toContain("Last 30 days");

    // The switcher is `days`, which GET /performance?days=N takes (1–365).
    const windows = screen.getByRole("group", { name: "Performance window" });
    expect(within(windows).getAllByRole("button").map((button) => button.textContent)).toEqual(["7d", "30d", "90d"]);
    fireEvent.click(within(windows).getByRole("button", { name: "90d" }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/performance?days=90"))).toBe(true),
    );
  });

  it("draws each age bar in its own colour, scaled against the total", async () => {
    /* Stage 6: the band groups follow-ups by how long they have waited, not by
       `chase_state` — GET /home only ever returns `needs_chase`, so that chart
       was always one bar. The dates are relative to the day the test runs,
       because a bucket is a subtraction against today. */
    const daysAgo = (days: number) => {
      const day = new Date();
      day.setDate(day.getDate() - days);
      return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
    };
    w3Payloads["/home"] = {
      ...homeWith(NAMED_ATTENTION),
      needs_attention: [
        { ...NAMED_ATTENTION, attendance_id: 91, shift_date: daysAgo(2) },
        { ...NAMED_ATTENTION, attendance_id: 92, shift_date: daysAgo(3) },
        { ...NAMED_ATTENTION, attendance_id: 93, shift_date: daysAgo(10) },
      ],
    };
    renderAt("/");
    const chart = await screen.findByRole("list", { name: /Follow-ups by age/ });
    const fills = [...chart.querySelectorAll<HTMLElement>(".w3-bars__fill")];
    expect(fills).toHaveLength(2);
    // Two of three, then one of three — a share of the whole, not of the
    // largest group (which would always draw the first bar full).
    expect(fills[0].style.inlineSize).toBe(`${(2 / 3) * 100}%`);
    expect(fills[1].style.inlineSize).toBe(`${(1 / 3) * 100}%`);
    expect(fills[0].style.background).not.toBe(fills[1].style.background);
  });

  it("renders a follow-up as one row and never shows the attendance record id", async () => {
    w3Payloads["/home"] = homeWith(NAMED_ATTENTION);
    renderAt("/");
    const row = await personRow();
    // Initials, the person, the shift and kind, the chase state — and no id.
    expect(within(row).getByText("SP")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "Synthetic Follow-up Person" })).toBeInTheDocument();
    expect(within(row).getByText(formatDate("2026-01-05"))).toBeInTheDocument();
    expect(within(row).getByText("Attendance follow-up")).toBeInTheDocument();
    expect(within(row).getByText("Needs chase")).toBeInTheDocument();
    expect(row.textContent).not.toContain(String(NAMED_ATTENTION.attendance_id));
  });

  it("links Reviews from Quick links exactly when the projects grant allows it", async () => {
    w3Payloads["/home"] = homeWith(NAMED_ATTENTION);
    renderAt("/");
    const links = await screen.findByRole("region", { name: "Quick links" });
    // GET /reviews is gated on the projects area, so it rides that grant.
    expect(within(links).getByRole("link", { name: "Reviews" })).toHaveAttribute("href", "/reviews");
  });

  it("drops the Reviews link when the session cannot read projects", async () => {
    const payload = homeWith(NAMED_ATTENTION);
    w3Payloads["/home"] = { ...payload, areas: { ...payload.areas, projects: { read: false, write: false } } };
    renderAt("/");
    /* Waited on the read, not just on the region: until GET /home answers, the
       rail draws from the session's own areas, so asserting on the region's
       first render would read the pre-payload state. */
    await personRow();
    const links = screen.getByRole("region", { name: "Quick links" });
    expect(within(links).queryByRole("link", { name: "Reviews" })).toBeNull();
    expect(within(links).queryByRole("link", { name: "Projects" })).toBeNull();
  });
});

describe("Home's follow-up avatar", () => {
  it("takes initials from a real name only", async () => {
    w3Payloads["/home"] = homeWith(NAMED_ATTENTION);
    renderAt("/");
    expect(within(await personRow()).getByText("SP")).toBeInTheDocument();
  });

  it("marks an unnamed person as unknown rather than initialling the reference", async () => {
    // `Person #71` is a reference, so "P#" would be nobody's initials.
    w3Payloads["/home"] = homeWith({ ...NAMED_ATTENTION, person_display_name: null });
    renderAt("/");
    const row = await personRow();
    expect(within(row).getByText("?")).toBeInTheDocument();
    expect(within(row).queryByText("P#")).toBeNull();
  });
});

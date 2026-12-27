/**
 * W4 auth follow-ups, driven from the QA evidence in
 * `sigma-w3-gate/fe-followup/summary.md` §2-3 (Observations C and D).
 *
 * Everything here runs through the real `AuthProvider`, the real `appRoutes`,
 * both guards and the real `AppShell` under `createMemoryRouter`; only the
 * transport, the clock and `pageshow` are synthetic.
 *
 * 1. **Observation C** — a preview sign-out with no session POSTs `/logout`
 *    (invariant I1) and the real backend answers
 *    `401 {"error":{"code":"HTTP_ERROR","message":"Missing bearer token"}}`.
 *    That is the server saying there was nothing to end, so a sign-out that
 *    succeeded may not be reported as a failure — but only once `GET /session`
 *    has confirmed the absence. An unconfirmed one still leaves preview and
 *    still warns that a server session may be live.
 * 2. A production build may not offer or enter MOCKED preview at all, not even
 *    with `VITE_MOCK_AUTH=true`; an outage there is a retryable error.
 * 3. **Observation D** — the 10s session deadline is a client timeout, not
 *    evidence that the API is unreachable, and the copy may not claim it is.
 * 4. A W3 read is bounded too (fetch *and* body), as an ordinary retryable
 *    error that buries nothing and resurrects nothing.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Outlet, RouterProvider, createMemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { setCsrfToken } from "../lib/api";
import { AuthProvider, useAuth, type AuthContextValue } from "../lib/auth";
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
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
  areas: serverAreas("admin"),
};
const BAD_GATEWAY = () => json(502, { detail: "Bad gateway" });
/** Exactly what the live backend answers a bearer-less POST /logout. */
const MISSING_BEARER = () =>
  json(401, {
    data: null,
    meta: {},
    error: { code: "HTTP_ERROR", message: "Missing bearer token", details: {} },
  });

/** A record only an authorized 200 could have put on screen. */
const MARKER_PERSON = {
  id: 71, slug: "synthetic-marker", display_name: "Synthetic Marker Person",
  active: true, sort_order: 1, created_at: "2026-12-20",
};

/** The session the *server* holds, independent of anything the SPA believes. */
let signedIn: typeof ADMIN | null = null;
let sessionQueue: Array<() => Response | Promise<Response>> = [];
let logoutQueue: Array<() => Response | Promise<Response>> = [];
/** Status every W3 read answers with, and per-read overrides. */
let w3Status = 200;
let w3Payloads: Record<string, unknown> = {};
/** Reads that never answer: `"fetch"` stalls the response, `"body"` the JSON. */
let w3Stall: Record<string, "fetch" | "body"> = {};
/** Signals handed to the W3 transport, so an abort is provable. */
let w3Signals: Array<AbortSignal | undefined> = [];

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) {
    const override = sessionQueue.shift();
    if (override) return override();
    return signedIn
      ? json(200, { data: signedIn, meta: {}, error: null })
      : json(401, { detail: "Not authenticated" });
  }
  if (url.includes("/auth/login") && method === "POST") {
    signedIn = ADMIN;
    return json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null });
  }
  if (url.includes("/auth/logout") && method === "POST") {
    const override = logoutQueue.shift();
    if (override) return override();
    // The real backend: with no bearer/session there is nothing to revoke.
    if (!signedIn) return MISSING_BEARER();
    signedIn = null;
    return json(200, { data: { logged_out: true }, meta: {}, error: null });
  }
  const path = url.replace(/^.*\/api\/v1\/platform/, "").replace(/\?.*$/, "");
  const stall = w3Stall[path];
  if (stall) {
    w3Signals.push(init?.signal ?? undefined);
    if (stall === "fetch") return new Promise<Response>(() => {});
    return {
      ok: true, status: 200, headers: new Headers(), json: () => new Promise(() => {}),
    } as unknown as Response;
  }
  const w3 = path in w3Payloads ? w3Payloads[path] : w3ReadData(url);
  if (w3 !== undefined) {
    if (w3Status === 200) return json(200, { data: w3, meta: {}, error: null });
    return json(w3Status, { data: null, meta: {}, error: { code: "denied", message: "No." } });
  }
  return json(404, { detail: "Not found" });
});

const sessionCalls = () =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/session")).length;
const logoutPosts = () =>
  fetchMock.mock.calls.filter(
    ([input, init]) =>
      String(input).includes("/auth/logout") &&
      ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === "POST",
  ).length;
const peopleReads = () =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes("/platform/people")).length;
/** Every record still in the query cache: concealment has to hold here too. */
const cachedRecords = (client: QueryClient) =>
  client.getQueryCache().getAll().map((q) => JSON.stringify(q.state.data ?? null)).join(" ");

let authProbe!: AuthContextValue;
function AuthProbe() {
  authProbe = useAuth();
  return null;
}
function LocationProbe() {
  const location = useLocation();
  return <output data-testid="loc">{`${location.pathname}${location.search}`}</output>;
}
const loc = () => screen.getByTestId("loc").textContent;

function renderAt(path: string) {
  const router = createMemoryRouter(
    [{ element: (<><LocationProbe /><Outlet /></>), children: appRoutes }],
    { initialEntries: [path] },
  );
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <AuthProbe />
          <RouterProvider router={router} />
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  return { router, queryClient };
}

async function signOut(user: ReturnType<typeof userEvent.setup>, who: RegExp = /synthetic/i) {
  await user.click(await screen.findByRole("button", { name: who }));
  await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
}

/** Enter preview from the login screen (dev build, nothing signed in). */
async function enterPreview(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByText("MOCKED");
  await user.click(screen.getByRole("button", { name: /continue in preview/i }));
  await screen.findByRole("heading", { level: 1, name: "Home" });
}

beforeEach(() => {
  window.localStorage.clear();
  signedIn = null;
  sessionQueue = [];
  logoutQueue = [];
  w3Status = 200;
  w3Payloads = { "/people": { items: [MARKER_PERSON], total: 1 } };
  w3Stall = {};
  w3Signals = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setCsrfToken(null);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.useRealTimers();
  setCsrfToken(null);
});

/* -------------------------------------------------------------------------- */
/* 1. Preview sign-out against the real 401                                     */
/* -------------------------------------------------------------------------- */

describe("W4-1 preview sign-out and the backend's 401", () => {
  it("still POSTs /logout, then finishes signed out with no failure message", async () => {
    vi.stubEnv("VITE_MOCK_AUTH", "true");
    const user = userEvent.setup();
    renderAt("/login");
    await enterPreview(user);

    await signOut(user, /preview/i);

    // I1 is untouched: the POST goes out blind, because a preview may be
    // standing over a real cookie.
    await waitFor(() => expect(logoutPosts()).toBe(1));
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    // The server confirmed there was nothing to end, so this sign-out worked.
    await waitFor(() => expect(authProbe.serverSession).toBe("confirmed-absent"));
    expect(authProbe.status).toBe("unauthenticated");
    expect(authProbe.logoutError).toBeNull();
    expect(screen.queryByText(/could not sign out/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("reconciles the 401 against GET /session rather than trusting it", async () => {
    vi.stubEnv("VITE_MOCK_AUTH", "true");
    const user = userEvent.setup();
    renderAt("/login");
    await enterPreview(user);
    const before = sessionCalls();

    await signOut(user, /preview/i);
    await waitFor(() => expect(loc()).toMatch(/^\/login/));

    // One fresh GET /session: the 401 on its own is not the answer.
    expect(sessionCalls()).toBe(before + 1);
  });

  it("leaves preview and warns when the reconciliation is uncertain", async () => {
    vi.stubEnv("VITE_MOCK_AUTH", "true");
    const user = userEvent.setup();
    renderAt("/login");
    await enterPreview(user);

    // The sign-out 401s and the reconciliation never gets an answer.
    sessionQueue = [BAD_GATEWAY];
    await signOut(user, /preview/i);

    await waitFor(() => expect(logoutPosts()).toBe(1));
    // Preview is left regardless — they asked to sign out...
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    expect(screen.queryByRole("heading", { level: 1, name: "Home" })).not.toBeInTheDocument();
    expect(authProbe.user).toBeNull();
    // ...and nothing claims the server session is gone.
    expect(authProbe.status).toBe("unavailable");
    expect(authProbe.serverSession).toBe("unknown");
    expect(screen.getByText(/a session may still be active/i)).toBeInTheDocument();
  });

  it("reports the failure when the reconciliation finds a live session", async () => {
    vi.stubEnv("VITE_MOCK_AUTH", "true");
    const user = userEvent.setup();
    renderAt("/login");
    await enterPreview(user);

    // The 401 came back while another tab's cookie is very much alive.
    logoutQueue = [MISSING_BEARER];
    signedIn = ADMIN;
    await signOut(user, /preview/i);

    await waitFor(() => expect(logoutPosts()).toBe(1));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);
    await waitFor(() => expect(authProbe.serverSession).toBe("confirmed-present"));
  });

  it("leaves a real sign-out's 401 reported as a failure", async () => {
    signedIn = ADMIN;
    const user = userEvent.setup();
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    // A real session, a sign-out the server refuses, and no answer after it.
    logoutQueue = [MISSING_BEARER];
    sessionQueue = [BAD_GATEWAY];
    await signOut(user);

    await waitFor(() => expect(logoutPosts()).toBe(1));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);
    expect(authProbe.serverSession).toBe("unknown");
  });
});

/* -------------------------------------------------------------------------- */
/* 2. Production builds have no preview at all                                  */
/* -------------------------------------------------------------------------- */

describe("W4-2 MOCKED preview is a development-build affordance", () => {
  beforeEach(() => {
    vi.stubEnv("DEV", false);
    vi.stubEnv("VITE_MOCK_AUTH", "true");
  });

  it("offers no preview on the sign-in screen", async () => {
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });
    await waitFor(() => expect(authProbe.status).toBe("unauthenticated"));

    expect(screen.queryByText("MOCKED")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /continue in preview/i })).not.toBeInTheDocument();
    expect(authProbe.isMocked).toBe(false);
  });

  it("refuses to enter preview even when asked directly", async () => {
    renderAt("/login");
    await waitFor(() => expect(authProbe.status).toBe("unauthenticated"));

    let granted: boolean | undefined;
    await act(async () => {
      granted = authProbe.loginAsMockedPreview();
    });
    expect(granted).toBe(false);
    expect(authProbe.user).toBeNull();
    expect(loc()).toMatch(/^\/login/);
  });

  it("shows a retryable error instead of preview when the API is down", async () => {
    signedIn = ADMIN;
    sessionQueue = [BAD_GATEWAY];
    renderAt("/team");

    await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/team")}`));
    expect(authProbe.status).toBe("unavailable");
    expect(screen.queryByText("MOCKED")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /continue in preview/i })).not.toBeInTheDocument();

    // Retryable: the recovery notice owns the retry.
    const user = userEvent.setup();
    const before = sessionCalls();
    await user.click(screen.getByRole("button", { name: /check session/i }));
    await waitFor(() => expect(sessionCalls()).toBe(before + 1));
    // The guard owns the landing (a `next` only the form may honour), so the
    // proof is that the session was recovered without any preview involved.
    await waitFor(() => expect(authProbe.status).toBe("authenticated"));
    expect(await screen.findByRole("heading", { level: 1, name: "Home" })).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* 3. The session deadline is a timeout, not an unreachable API                 */
/* -------------------------------------------------------------------------- */

describe.each(["fetch", "body"] as const)("W4-3 session deadline (%s)", (phase) => {
  it("says the check timed out instead of claiming the API is unreachable", async () => {
    signedIn = ADMIN;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    sessionQueue.push(() => phase === "fetch" ? new Promise<Response>(() => {}) : {
      ok: true, status: 200, headers: new Headers(), json: () => new Promise(() => {}),
    } as unknown as Response);
    vi.useFakeTimers();
    await act(async () => { void authProbe.refreshSession(); });
    const signal = fetchMock.mock.calls[fetchMock.mock.calls.length - 1]?.[1]?.signal;

    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });

    // The deadline and the abort are unchanged.
    expect(signal?.aborted).toBe(true);
    expect(authProbe.status).toBe("unavailable");
    expect(authProbe.serverSession).toBe("unknown");
    // What changed is the claim: a stalled request is not a dead API.
    expect(authProbe.previewReason).toBe("timeout");
    // Both the recovery notice and the (dev-only) preview offer say so.
    expect(screen.getAllByText(/session check timed out/i).length).toBeGreaterThan(0);
    expect(screen.queryByText(/not reachable/i)).not.toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* 4. W3 reads are bounded too                                                  */
/* -------------------------------------------------------------------------- */

describe.each(["fetch", "body"] as const)("W4-4 W3 read deadline (%s)", (phase) => {
  it("ends a stalled read as an ordinary retryable error", async () => {
    signedIn = ADMIN;
    w3Stall = { "/people": phase };
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderAt("/people");
    await screen.findByRole("heading", { level: 1, name: "People" });
    await waitFor(() => expect(peopleReads()).toBe(1));

    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });

    expect(w3Signals[0]?.aborted).toBe(true);
    // Not a denial: the page is still the page, with a retryable message — and
    // from W5 a Retry control that asks this same read again.
    expect(screen.getByText(/timed out before the server answered/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "People" })).toBeInTheDocument();
    expect(loc()).toBe("/people");
    expect(authProbe.status).toBe("authenticated");
  });

  it("does not resurrect records a denial already concealed", async () => {
    signedIn = ADMIN;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { queryClient } = renderAt("/people");
    expect(await screen.findByText(MARKER_PERSON.display_name)).toBeInTheDocument();

    // The area is refused, which buries the records...
    w3Status = 403;
    await act(async () => { await queryClient.refetchQueries({ queryKey: ["w3"] }); });
    await waitFor(() => expect(screen.queryByText(MARKER_PERSON.display_name)).not.toBeInTheDocument());

    // ...and a later read that times out may not hand them back.
    w3Status = 200;
    w3Stall = { "/people": phase };
    await act(async () => {
      void queryClient.refetchQueries({ queryKey: ["w3"] });
      await vi.advanceTimersByTimeAsync(15_000);
    });

    expect(screen.queryByText(MARKER_PERSON.display_name)).not.toBeInTheDocument();
    expect(cachedRecords(queryClient)).not.toContain(MARKER_PERSON.display_name);
  });

  it("leaves an eager 401 to the session path, untimed", async () => {
    signedIn = ADMIN;
    w3Status = 401;
    renderAt("/people");
    await screen.findByRole("heading", { level: 1, name: "People" });

    // The 401 is acted on from the status line, with no deadline involved.
    await waitFor(() => expect(sessionCalls()).toBeGreaterThan(1));
    expect(screen.queryByText(MARKER_PERSON.display_name)).not.toBeInTheDocument();
  });

  it("lets an unmount abort stay an abort", async () => {
    signedIn = ADMIN;
    w3Stall = { "/people": phase };
    const { router } = renderAt("/people");
    await screen.findByRole("heading", { level: 1, name: "People" });
    await waitFor(() => expect(peopleReads()).toBe(1));

    await act(async () => { await router.navigate("/team"); });
    await screen.findByRole("heading", { level: 1, name: "Team" });

    // The read's signal is aborted by the unmount, not by a deadline that was
    // never reached — and nothing crashed on the way out.
    expect(w3Signals[0]?.aborted).toBe(true);
    expect(loc()).toBe("/team");
  });
});

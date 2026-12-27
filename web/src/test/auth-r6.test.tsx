/**
 * Round-6 regressions for the locked auth state table.
 *
 * Every case here runs through the real `AuthProvider`, the real `appRoutes`,
 * both guards and the real `AppShell` under `createMemoryRouter` — only the
 * transport and `pageshow` are synthetic. They reproduce the three round-5 code
 * findings through the visible UI:
 *
 * - **Critical:** a sign-out taken locally while a real server session may exist
 *   (unknown knowledge treated as confirmed absence), including forced mock mode.
 * - **Important 1:** retained sign-in/sign-out feedback vanishing when the
 *   reconciliation lands on the *other* screen.
 * - **Important 2:** an old "Could not sign out" alert resurfacing after a later
 *   login succeeded.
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
  // A live session/login payload must carry the server's complete areas map.
  areas: serverAreas("admin"),
};
const BAD_GATEWAY = () => json(502, { detail: "Bad gateway" });

/** The session the *server* holds, independent of anything the SPA believes. */
let signedIn: typeof ADMIN | null = null;
/** When true POST /logout 500s and the server session stays live. */
let logoutFails = false;
/** Per-call overrides, consumed in request order (the queue beats swapping). */
let sessionQueue: Array<() => Response | Promise<Response>> = [];
let loginQueue: Array<() => Response | Promise<Response>> = [];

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
    const override = loginQueue.shift();
    if (override) return override();
    signedIn = ADMIN;
    return json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null });
  }
  if (url.includes("/auth/logout") && method === "POST") {
    if (logoutFails) return json(500, { detail: "Logout exploded" });
    // What the real backend answers a sign-out carrying no session at all — the
    // preview case, where the POST still goes out and there is nothing to end
    // (QA §2: `401 HTTP_ERROR / Missing bearer token`).
    if (!signedIn) {
      return json(401, {
        data: null,
        meta: {},
        error: { code: "HTTP_ERROR", message: "Missing bearer token", details: {} },
      });
    }
    signedIn = null;
    return json(200, { data: { logged_out: true }, meta: {}, error: null });
  }
  // W3 reads are not what this suite exercises; answer them with valid empty
  // payloads so the 404 fallthrough below cannot conceal the asserted page.
  const w3 = w3ReadData(url);
  if (w3 !== undefined) return json(200, { data: w3, meta: {}, error: null });
  return json(404, { detail: "Not found" });
});

const sessionCalls = () =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/session")).length;

/** POST /logout calls, so "a real sign-out was sent" is provable. */
const logoutPosts = () =>
  fetchMock.mock.calls.filter(
    ([input, init]) =>
      String(input).includes("/auth/logout") &&
      ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === "POST",
  ).length;

const loginPosts = () =>
  fetchMock.mock.calls.filter(
    ([input, init]) =>
      String(input).includes("/auth/login") &&
      ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === "POST",
  ).length;

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((settle) => {
    resolve = settle;
  });
  return { promise, resolve };
}

/**
 * The provider's own handle, so a test can raise an operation the UI has no
 * button for at that moment, and read the knowledge the table specifies.
 * Everything *rendered* still goes through the real router and guards.
 */
let authProbe!: AuthContextValue;

function AuthProbe() {
  authProbe = useAuth();
  return null;
}

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="loc">{`${location.pathname}${location.search}`}</output>;
}

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      {
        element: (
          <>
            <LocationProbe />
            <Outlet />
          </>
        ),
        children: appRoutes,
      },
    ],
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

const loc = () => screen.getByTestId("loc").textContent;

/** Dispatch a bfcache restore. jsdom's Event has no `persisted`, so we add it. */
function firePageShow(persisted: boolean) {
  const event = new Event("pageshow");
  Object.defineProperty(event, "persisted", { value: persisted });
  window.dispatchEvent(event);
}

/** Open the account menu in the shell and press Sign out. */
async function signOut(user: ReturnType<typeof userEvent.setup>, who: RegExp = /synthetic/i) {
  await user.click(await screen.findByRole("button", { name: who }));
  await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
}

async function typeCredentials(user: ReturnType<typeof userEvent.setup>) {
  await user.clear(screen.getByLabelText("Username"));
  await user.clear(screen.getByLabelText("Password"));
  await user.type(screen.getByLabelText("Username"), "synth_admin");
  await user.type(screen.getByLabelText("Password"), "pw");
}

beforeEach(() => {
  window.localStorage.clear();
  signedIn = null;
  logoutFails = false;
  sessionQueue = [];
  loginQueue = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setCsrfToken(null);
});

afterEach(() => {
  vi.unstubAllEnvs();
  setCsrfToken(null);
});

/* -------------------------------------------------------------------------- */
/* R5 Critical: unknown knowledge is not confirmed absence                      */
/* -------------------------------------------------------------------------- */

describe("R6-C1: a preview entered over unknown knowledge still signs out on the server", () => {
  it.each([
    ["a 502", BAD_GATEWAY],
    ["a network error", () => Promise.reject(new TypeError("Failed to fetch"))],
  ])(
    "sends POST /logout when the initial session check failed with %s",
    async (_label, probe) => {
      // A real session is standing on the server the whole time; the SPA just
      // never got an answer about it.
      signedIn = ADMIN;
      sessionQueue = [probe];
      renderAt("/login");
      await screen.findByText("MOCKED");

      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: /continue in preview/i }));
      await waitFor(() => expect(loc()).toBe("/"));
      await screen.findByRole("heading", { level: 1, name: "Home" });
      // Preview knows nothing about the cookie: it may not claim absence.
      expect(authProbe.serverSession).toBe("unknown");

      await signOut(user, /preview/i);

      // The obligation is the server's session, not the preview badge.
      await waitFor(() => expect(logoutPosts()).toBe(1));
      expect(signedIn).toBeNull();
      await waitFor(() => expect(loc()).toMatch(/^\/login/));
      expect(screen.queryByRole("heading", { level: 1, name: "Home" })).not.toBeInTheDocument();

      // ...so a page restored from the bfcache cannot bring it back either.
      const callsBefore = sessionCalls();
      await act(async () => {
        firePageShow(true);
      });
      await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
      await waitFor(() => expect(loc()).toMatch(/^\/login/));
      expect(screen.queryByRole("heading", { level: 1, name: "Home" })).not.toBeInTheDocument();
      expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();
    },
  );
});

describe("R6-C1: a preview sign-out that fails keeps the revocation obligation", () => {
  it("rejects, reconciles, stays in preview, and sends another POST on retry", async () => {
    signedIn = ADMIN;
    sessionQueue = [BAD_GATEWAY];
    renderAt("/login");
    await screen.findByText("MOCKED");

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /continue in preview/i }));
    await screen.findByRole("heading", { level: 1, name: "Home" });

    // The sign-out reaches the server and fails, and its reconciliation is a
    // gateway failure too: nothing is confirmed either way.
    logoutFails = true;
    sessionQueue = [BAD_GATEWAY];
    await signOut(user, /preview/i);

    await waitFor(() => expect(logoutPosts()).toBe(1));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);
    // No false success: the preview shell stays, the router does not move, and
    // the gate opens again once the reconciliation settles.
    await waitFor(() => expect(authProbe.status).toBe("authenticated"));
    expect(loc()).toBe("/");
    expect(screen.getByRole("heading", { level: 1, name: "Home" })).toBeInTheDocument();
    expect(authProbe.serverSession).toBe("unknown");
    expect(screen.queryByText(/checking your session/i)).not.toBeInTheDocument();

    // The obligation survived, so a retry is a real POST — and it works.
    logoutFails = false;
    await signOut(user, /preview/i);
    await waitFor(() => expect(logoutPosts()).toBe(2));
    await waitFor(() => expect(loc()).toBe("/login"));
    expect(signedIn).toBeNull();
    expect(authProbe.serverSession).toBe("confirmed-absent");
    expect(screen.queryByText(/could not sign out/i)).not.toBeInTheDocument();
  });
});

describe("R6-C1: forced mock mode cannot suppress server revocation", () => {
  beforeEach(() => {
    vi.stubEnv("VITE_MOCK_AUTH", "true");
  });

  it("still sends POST /logout after a real login", async () => {
    renderAt("/login");
    // Forced mode offers preview even though the API answered 401 — and that
    // eligibility is the only thing it may decide.
    await screen.findByText("MOCKED");

    const user = userEvent.setup();
    await typeCredentials(user);
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(loc()).toBe("/"));
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(loginPosts()).toBe(1);
    expect(signedIn).toBe(ADMIN);

    await signOut(user);

    await waitFor(() => expect(logoutPosts()).toBe(1));
    expect(signedIn).toBeNull();
    await waitFor(() => expect(loc()).toMatch(/^\/login/));

    const callsBefore = sessionCalls();
    await act(async () => {
      firePageShow(true);
    });
    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    expect(screen.queryByRole("heading", { level: 1, name: "Home" })).not.toBeInTheDocument();
  });

  it("revokes even when the server previously confirmed there is no session", async () => {
    renderAt("/login");
    await screen.findByText("MOCKED");
    await waitFor(() => expect(authProbe.serverSession).toBe("confirmed-absent"));

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /continue in preview/i }));
    await screen.findByRole("heading", { level: 1, name: "Home" });

    await signOut(user, /preview/i);
    await waitFor(() => expect(loc()).toBe("/login"));
    // Another tab may have signed in since that answer; always revoke.
    expect(logoutPosts()).toBe(1);

    // It may not answer a session ask for the server, though: a persisted
    // restore still runs its own GET /session.
    const callsBefore = sessionCalls();
    await act(async () => {
      firePageShow(true);
    });
    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
  });
});

/* -------------------------------------------------------------------------- */
/* R5 Important 1: feedback survives reconciliation onto the other screen       */
/* -------------------------------------------------------------------------- */

describe("R6-I1: retained feedback follows the reconciliation to either screen", () => {
  it("keeps the sign-out alert when the reconciliation cannot reach the server", async () => {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    // The sign-out fails and its reconciliation is a gateway failure, so the
    // guard moves the visitor off the shell that raised the error.
    sessionQueue = [BAD_GATEWAY];
    const user = userEvent.setup();
    await signOut(user);

    await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/team")}`));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);
    expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();
    // The revocation was never confirmed, and the cookie may still be live.
    expect(authProbe.serverSession).toBe("unknown");
    expect(authProbe.status).toBe("unavailable");
  });

  it("keeps a sign-in notice on the shell when the failed login had created the session", async () => {
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    // The POST mints the session and *then* fails: the response is lost, so the
    // outcome is unknown until GET /session answers.
    loginQueue = [
      () => {
        signedIn = ADMIN;
        return json(500, { detail: "Login exploded" });
      },
    ];
    const user = userEvent.setup();
    await typeCredentials(user);
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    // The reconciliation finds a real session, so the shell is correct...
    await waitFor(() => expect(loc()).toBe("/"));
    await screen.findByRole("heading", { level: 1, name: "Home" });

    // ...and the visitor is still owed the explanation, exactly once.
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent(/the sign-in response could not be verified/i);
    // A recovered notice is not a login error.
    expect(authProbe.loginError).toBeNull();

    await user.click(screen.getByRole("button", { name: /dismiss sign-in message/i }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });
});

/* -------------------------------------------------------------------------- */
/* R5 Important 2: a later successful login retires the old sign-out error      */
/* -------------------------------------------------------------------------- */

describe("R6-I2: an old sign-out failure does not outlive a later successful login", () => {
  /** Fail a sign-out, then lose the reconciliation to a gateway failure. */
  async function failSignOut(user: ReturnType<typeof userEvent.setup>) {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });
    sessionQueue = [BAD_GATEWAY];
    await signOut(user);
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);
    logoutFails = false;
  }

  it("clears it when a login pending behind a bfcache restore succeeds", async () => {
    const user = userEvent.setup();
    await failSignOut(user);

    // A fresh sign-in is submitted and held open...
    const pendingLogin = deferred<Response>();
    loginQueue = [() => pendingLogin.promise];
    await typeCredentials(user);
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(loginPosts()).toBe(1));

    // ...and the page comes back from the bfcache while it is pending, so the
    // login settles with a session check still owed.
    act(() => {
      firePageShow(true);
    });

    signedIn = ADMIN;
    await act(async () => {
      pendingLogin.resolve(
        json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null }),
      );
    });

    await waitFor(() => expect(loc()).toBe("/team"));
    await screen.findByRole("heading", { level: 1, name: "Team" });
    expect(authProbe.logoutError).toBeNull();
    expect(screen.queryByText(/could not sign out/i)).not.toBeInTheDocument();

    // And it stays cleared through a later sign-out that works.
    await signOut(user);
    await waitFor(() => expect(loc()).toBe("/login"));
    expect(screen.queryByText(/could not sign out/i)).not.toBeInTheDocument();
  });

  it("clears it when an uncertain login is recovered by the session check", async () => {
    const user = userEvent.setup();
    await failSignOut(user);

    loginQueue = [
      () => {
        signedIn = ADMIN;
        return json(500, { detail: "Login exploded" });
      },
    ];
    await typeCredentials(user);
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(loc()).toBe("/"));
    await screen.findByRole("heading", { level: 1, name: "Home" });

    // The recovered notice is the current feedback; the old sign-out failure
    // belongs to an operation the successful session check has superseded.
    expect(screen.queryByText(/could not sign out/i)).not.toBeInTheDocument();
    expect(authProbe.logoutError).toBeNull();
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent(/the sign-in response could not be verified/i);
  });
});

/* -------------------------------------------------------------------------- */
/* The "unavailable" status                                                     */
/* -------------------------------------------------------------------------- */

describe("R6: settled-but-unknown session knowledge", () => {
  it("offers a recovery screen rather than claiming the visitor is signed out", async () => {
    signedIn = ADMIN;
    sessionQueue = [BAD_GATEWAY];
    renderAt("/team");

    await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/team")}`));
    // Never stuck loading...
    expect(screen.queryByText(/checking your session/i)).not.toBeInTheDocument();
    // ...never "signed out" while a cookie may exist...
    expect(authProbe.status).toBe("unavailable");
    expect(screen.getByText(/your server session could not be verified/i)).toBeInTheDocument();
    // ...and never protected content.
    expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();

    // "Check session" asks again through the same queue.
    const user = userEvent.setup();
    const callsBefore = sessionCalls();
    await user.click(screen.getByRole("button", { name: /check session/i }));
    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
    await waitFor(() => expect(loc()).toBe("/"));
    expect(await screen.findByRole("heading", { level: 1, name: "Home" })).toBeInTheDocument();
    expect(authProbe.status).toBe("authenticated");
  });
});

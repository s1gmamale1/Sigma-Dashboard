/**
 * Round-7 regressions for the locked auth state table.
 *
 * Two findings, both reproduced through the real `AuthProvider`, the real
 * `appRoutes`, both guards and the real `AppShell` under `createMemoryRouter` —
 * only the transport is synthetic:
 *
 * - **Important:** a 200 session/login payload whose `username` is not a
 *   nonempty *string* (`123`, `true`, `[]`, `{}`, `""`, `"   "`) signed the UI
 *   in. The locked table defines a valid session/login user as one with a
 *   nonempty string `username`; anything else is a **malformed** payload, which
 *   is not proof of absence either — it reconciles against `GET /session`.
 * - **Minor 1:** forced preview mode (`VITE_MOCK_AUTH=true`) plus an HTTP 403
 *   from `/session` told the visitor "The Sigma API is not reachable from this
 *   browser". The server answered; only the configuration offered the preview.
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

/** The session the *server* holds, independent of anything the SPA believes. */
let signedIn: typeof ADMIN | null = null;
/** Per-call overrides, consumed in request order. */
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

const loginPosts = () =>
  fetchMock.mock.calls.filter(
    ([input, init]) =>
      String(input).includes("/auth/login") &&
      ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === "POST",
  ).length;

const logoutPosts = () =>
  fetchMock.mock.calls.filter(
    ([input, init]) =>
      String(input).includes("/auth/logout") &&
      ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === "POST",
  ).length;

/**
 * The provider's own handle, so the knowledge the table specifies can be read
 * and an operation raised directly. Everything *rendered* still goes through the
 * real router and guards.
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

async function typeCredentials(user: ReturnType<typeof userEvent.setup>) {
  await user.clear(screen.getByLabelText("Username"));
  await user.clear(screen.getByLabelText("Password"));
  await user.type(screen.getByLabelText("Username"), "synth_admin");
  await user.type(screen.getByLabelText("Password"), "pw");
}

/** Open the account menu in the shell and press Sign out. */
async function signOut(user: ReturnType<typeof userEvent.setup>, who: RegExp = /synthetic/i) {
  await user.click(await screen.findByRole("button", { name: who }));
  await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
}

/** Every username a 200 may carry that is *not* a nonempty string. */
const MALFORMED_USERNAMES: Array<[string, unknown]> = [
  ["a number", 123],
  ["a boolean", true],
  ["an array", []],
  ["an object", {}],
  ["an empty string", ""],
  ["whitespace only", "   "],
];

beforeEach(() => {
  window.localStorage.clear();
  signedIn = null;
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
/* R7 Important: a username that is not a nonempty string is malformed           */
/* -------------------------------------------------------------------------- */

describe("R7-I1: GET /session with a username that is not a nonempty string", () => {
  it.each(MALFORMED_USERNAMES)(
    "does not sign the UI in when the payload carries %s",
    async (_label, username) => {
      sessionQueue = [() => json(200, { data: { ...ADMIN, username }, meta: {}, error: null })];
      renderAt("/team");

      // Malformed, so the guard may not show protected content...
      await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/team")}`));
      expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();
      expect(authProbe.user).toBeNull();

      // ...and it is *not* proof of absence either: knowledge stays unknown and
      // the visitor gets the recovery screen, never "you are signed out".
      expect(authProbe.serverSession).toBe("unknown");
      expect(authProbe.status).toBe("unavailable");
      expect(screen.getByText(/your server session could not be verified/i)).toBeInTheDocument();
      expect(screen.queryByText(/checking your session/i)).not.toBeInTheDocument();
    },
  );

  it("still accepts a valid nonempty string username", async () => {
    signedIn = ADMIN;
    renderAt("/team");

    await screen.findByRole("heading", { level: 1, name: "Team" });
    expect(authProbe.serverSession).toBe("confirmed-present");
    expect(authProbe.user?.username).toBe("synth_admin");
  });
});

describe("R7-I1: POST /login with a username that is not a nonempty string", () => {
  it.each(MALFORMED_USERNAMES)(
    "does not resolve as a successful sign-in when the response carries %s",
    async (_label, username) => {
      loginQueue = [
        () => json(200, { data: { ...ADMIN, username, csrf_token: "csrf-synth" }, meta: {}, error: null }),
      ];
      renderAt("/login");
      await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

      const user = userEvent.setup();
      await typeCredentials(user);
      await user.click(screen.getByRole("button", { name: "Sign in" }));

      // The POST happened and its body was rejected, so the form never
      // navigated and no user was accepted.
      await waitFor(() => expect(loginPosts()).toBe(1));
      await waitFor(() => expect(authProbe.status).not.toBe("loading"));
      expect(loc()).toMatch(/^\/login/);
      expect(screen.queryByRole("heading", { level: 1, name: "Home" })).not.toBeInTheDocument();
      expect(authProbe.user).toBeNull();
      expect(authProbe.loginError).not.toBeNull();
      expect(await screen.findByRole("alert")).toHaveTextContent(/something went wrong/i);

      // A malformed 2xx may still have minted a cookie, so the outcome was
      // reconciled against the server rather than assumed.
      expect(sessionCalls()).toBeGreaterThanOrEqual(2);
    },
  );

  it("rejects the caller's promise rather than resolving with a mapped user", async () => {
    loginQueue = [() => json(200, { data: { ...ADMIN, username: 123 }, meta: {}, error: null })];
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    await act(async () => {
      await expect(authProbe.login("synth_admin", "pw")).rejects.toThrowError();
    });
    await waitFor(() => expect(authProbe.status).not.toBe("loading"));
    expect(authProbe.user).toBeNull();
  });

  it("keeps the malformed-success reconciliation: a real session is still found", async () => {
    // The POST mints the session and answers with a payload this app cannot
    // read. The cookie is real, so GET /session — not the malformed body — has
    // the last word, and the visitor is owed the explanation.
    loginQueue = [
      () => {
        signedIn = ADMIN;
        return json(200, { data: { ...ADMIN, username: 123 }, meta: {}, error: null });
      },
    ];
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    const user = userEvent.setup();
    await typeCredentials(user);
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(loc()).toBe("/"));
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(authProbe.serverSession).toBe("confirmed-present");
    expect(authProbe.user?.username).toBe("synth_admin");
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent(/the sign-in response could not be verified/i);
    expect(authProbe.loginError).toBeNull();
  });
});

describe("R7-I1: the tolerated nested data.user payload", () => {
  it.each(MALFORMED_USERNAMES)(
    "does not sign the UI in when the nested user carries %s",
    async (_label, username) => {
      sessionQueue = [
        () => json(200, { data: { user: { ...ADMIN, username } }, meta: {}, error: null }),
      ];
      renderAt("/team");

      await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/team")}`));
      expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();
      expect(authProbe.user).toBeNull();
      expect(authProbe.serverSession).toBe("unknown");
      expect(authProbe.status).toBe("unavailable");
    },
  );

  it("still accepts a nested user with a valid username", async () => {
    sessionQueue = [
      () =>
        json(200, {
          data: { user: { ...ADMIN, username: "nested_admin" } },
          meta: {},
          error: null,
        }),
    ];
    renderAt("/team");

    await screen.findByRole("heading", { level: 1, name: "Team" });
    expect(authProbe.serverSession).toBe("confirmed-present");
    expect(authProbe.user?.username).toBe("nested_admin");
  });
});

/* -------------------------------------------------------------------------- */
/* R7 Minor 1: preview copy comes from why preview is offered                    */
/* -------------------------------------------------------------------------- */

describe("R7-M1: forced preview mode explains itself honestly", () => {
  beforeEach(() => {
    vi.stubEnv("VITE_MOCK_AUTH", "true");
  });

  it.each([
    ["403", () => json(403, { detail: "Forbidden" })],
    ["422", () => json(422, { detail: "Unprocessable" })],
    ["429", () => json(429, { detail: "Too many requests" })],
    ["500", () => json(500, { detail: "Boom" })],
    ["401", () => json(401, { detail: "Not authenticated" })],
  ])("does not claim the API is unreachable when the server answered %s", async (_label, probe) => {
    sessionQueue = [probe];
    renderAt("/login");
    await screen.findByText("MOCKED");

    // The server answered. Only the build configuration offered this preview.
    expect(screen.queryByText(/not reachable from this browser/i)).not.toBeInTheDocument();
    expect(
      screen.getByText(/preview mode is configured for this build/i),
    ).toBeInTheDocument();
  });

  it("still offers and grants the preview after a 403, without claiming absence", async () => {
    // A real session is standing on the server the whole time.
    signedIn = ADMIN;
    sessionQueue = [() => json(403, { detail: "Forbidden" })];
    renderAt("/login");
    await screen.findByText("MOCKED");
    expect(authProbe.serverSession).toBe("unknown");

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /continue in preview/i }));
    await waitFor(() => expect(loc()).toBe("/"));
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(authProbe.serverSession).toBe("unknown");

    // And revocation is untouched: unknown knowledge still sends POST /logout.
    await signOut(user, /preview/i);
    await waitFor(() => expect(logoutPosts()).toBe(1));
    expect(signedIn).toBeNull();
  });

  it("keeps the unreachable wording when the API really did not answer", async () => {
    sessionQueue = [() => Promise.reject(new TypeError("Failed to fetch"))];
    renderAt("/login");
    await screen.findByText("MOCKED");

    expect(screen.getByText(/not reachable from this browser/i)).toBeInTheDocument();
  });
});

describe("R7-M1: unforced preview still names the outage", () => {
  it.each([
    ["a network error", () => Promise.reject(new TypeError("Failed to fetch"))],
    ["a 502", () => json(502, { detail: "Bad gateway" })],
    ["a 503", () => json(503, { detail: "Unavailable" })],
  ])("says the API is not reachable after %s", async (_label, probe) => {
    sessionQueue = [probe];
    renderAt("/login");
    await screen.findByText("MOCKED");

    expect(screen.getByText(/not reachable from this browser/i)).toBeInTheDocument();
    expect(
      screen.queryByText(/preview mode is configured for this build/i),
    ).not.toBeInTheDocument();
  });
});

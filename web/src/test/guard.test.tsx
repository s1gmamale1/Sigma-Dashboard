import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Outlet, RouterProvider, createMemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { appRoutes } from "../app/router";
import { ThemeProvider } from "../app/theme";
import { ApiError } from "../lib/api";
import { AuthProvider, useAuth, type AuthContextValue } from "../lib/auth";
import { safeNextPath } from "../lib/redirect";
import { serverAreas, w3ReadData } from "./serverFixtures";
import { projectDetail } from "./deliveryFixtures";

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

/**
 * The delivery reads this suite may trip over: the project record the guard
 * tests deep-link into, and the lists its shell asks for. Typed through the
 * shared fixtures, so a contract change fails the build here too.
 */
function deliveryReadData(url: string): unknown {
  if (/\/projects\/\d+$/.test(url)) return projectDetail();
  if (url.includes("/projects") || url.includes("/reviews")) return { items: [], total: 0 };
  return undefined;
}

// A live session/login payload must carry the server's complete areas map.
const ADMIN = { username: "synth_admin", display_name: "Synthetic Admin", role: "admin", must_change_password: false, areas: serverAreas("admin") };
const VIEWER = { username: "synth_viewer", display_name: "Synthetic Viewer", role: "viewer", must_change_password: false, areas: serverAreas("viewer") };

let signedIn: typeof ADMIN | null = null;
let sessionDelay: Promise<void> | null = null;
/** When true POST /logout 500s and the server session stays live. */
let logoutFails = false;
/** When set, POST /login answers with this instead of minting a session. */
let loginFailure: (() => Response) | null = null;
/**
 * Per-call overrides, consumed in request order. The queue beats swapping a
 * shared handler: operations are serialized, so the body of the first call
 * starts a microtask *after* the call and would otherwise pick up the handler
 * meant for the second.
 */
let sessionQueue: Array<() => Response | Promise<Response>> = [];
let loginQueue: Array<() => Response | Promise<Response>> = [];
/** Holds POST /logout open so the interval while it is pending is observable. */
let logoutDelay: Promise<void> | null = null;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) {
    const override = sessionQueue.shift();
    if (override) return override();
    if (sessionDelay) await sessionDelay;
    return signedIn ? json(200, { data: signedIn, meta: {}, error: null }) : json(401, { detail: "Not authenticated" });
  }
  if (url.includes("/auth/login") && method === "POST") {
    const override = loginQueue.shift();
    if (override) return override();
    if (loginFailure) return loginFailure();
    signedIn = ADMIN;
    return json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null });
  }
  if (url.includes("/auth/logout") && method === "POST") {
    if (logoutDelay) await logoutDelay;
    if (logoutFails) return json(500, { detail: "Logout exploded" });
    signedIn = null;
    return json(200, { data: { logged_out: true }, meta: {}, error: null });
  }
  // W3 reads are not what this suite exercises; answer them with valid empty
  // payloads so the 404 fallthrough below cannot conceal the asserted page.
  const w3 = w3ReadData(url);
  if (w3 !== undefined) return json(200, { data: w3, meta: {}, error: null });
  // Delivery reads are not what this suite exercises either, and a 404 on a
  // project read is the generic concealment answer — it would replace the
  // asserted workspace with the not-found page. One valid project payload keeps
  // the fallthrough from deciding what this suite is testing.
  const delivery = deliveryReadData(url);
  if (delivery !== undefined) return json(200, { data: delivery, meta: {}, error: null });
  return json(404, { detail: "Not found" });
});

/** How many times GET /session has been asked, so a revalidation is provable. */
const sessionCalls = () =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/session")).length;

/** POST /logout calls, so "a real sign-out was sent" is provable. */
const logoutPosts = () =>
  fetchMock.mock.calls.filter(
    ([input, init]) =>
      String(input).includes("/auth/logout") &&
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
 * The provider's own handle, so a test can raise an auth operation the UI has
 * no button for at that moment — a sign-out while the shell sits behind the
 * loading gate, say. Everything *rendered* still goes through the real router
 * and the real guards.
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

beforeEach(() => {
  window.localStorage.clear();
  signedIn = null;
  sessionDelay = null;
  logoutFails = false;
  loginFailure = null;
  sessionQueue = [];
  loginQueue = [];
  logoutDelay = null;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});

const GUARDED = ["/", "/projects", "/projects/12", "/reviews", "/team", "/admin"];

describe("RequireSession", () => {
  it("shows a neutral loading state while GET /session is pending", async () => {
    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });
    signedIn = ADMIN;
    renderAt("/projects");
    expect(screen.getByText(/checking your session/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();
    release();
    expect(await screen.findByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument();
  });

  it.each(GUARDED)("signed-out deep link %s redirects to /login with next", async (path) => {
    renderAt(path);
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    const expected = path === "/" ? "/login" : `/login?next=${encodeURIComponent(path)}`;
    expect(loc()).toBe(expected);
    expect(screen.getByRole("heading", { level: 1, name: "Sign in to Sigma" })).toBeInTheDocument();
  });

  it.each(GUARDED.filter((p) => p !== "/"))("login returns to the deep link %s", async (path) => {
    renderAt(path);
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Username"), "synth_admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(loc()).toBe(path));
    const heading = path === "/admin" ? "Admin" : path === "/projects/12" ? projectDetail().name : path.slice(1, 2).toUpperCase() + path.slice(2);
    expect(await screen.findByRole("heading", { level: 1, name: heading })).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 50));
    expect(loc()).toBe(path);
  });

  it.each(["//evil.com", "https://evil.com", "/\\evil.com", "javascript:alert(1)", "/login"])(
    "rejects open redirect next=%s and lands on /",
    async (evil) => {
      renderAt(`/login?next=${encodeURIComponent(evil)}`);
      await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });
      const user = userEvent.setup();
      await user.type(screen.getByLabelText("Username"), "synth_admin");
      await user.type(screen.getByLabelText("Password"), "pw");
      await user.click(screen.getByRole("button", { name: "Sign in" }));
      await waitFor(() => expect(loc()).toBe("/"));
    },
  );

  it("/login while already signed in redirects to /", async () => {
    signedIn = ADMIN;
    renderAt("/login");
    await waitFor(() => expect(loc()).toBe("/"));
    expect(await screen.findByRole("heading", { level: 1, name: "Home" })).toBeInTheDocument();
  });

  it("/login?next=/team while already signed in still goes to /", async () => {
    signedIn = ADMIN;
    renderAt("/login?next=%2Fteam");
    await waitFor(() => expect(loc()).toBe("/"));
  });

  it("logout clears the query cache and lands on /login", async () => {
    signedIn = ADMIN;
    const { queryClient } = renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });
    queryClient.setQueryData(["cached"], { secret: "signed-in data" });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
    await waitFor(() => expect(loc()).toBe("/login"));
    expect(queryClient.getQueryCache().getAll()).toHaveLength(0);
  });
});

describe("RequireSession after a bfcache restore", () => {
  it("hides the protected view behind the session gate while /session revalidates", async () => {
    signedIn = ADMIN;
    renderAt("/projects");
    await screen.findByRole("heading", { level: 1, name: "Projects" });

    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });

    act(() => {
      firePageShow(true);
    });

    // The restored page must not keep showing protected content on trust.
    expect(screen.getByText(/checking your session/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();

    release();
    expect(await screen.findByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument();
  });

  it("sends a restored page whose session is gone to /login?next=", async () => {
    signedIn = ADMIN;
    renderAt("/projects");
    await screen.findByRole("heading", { level: 1, name: "Projects" });

    signedIn = null;
    await act(async () => {
      firePageShow(true);
    });

    await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/projects")}`));
    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();
  });

  it("leaves a normal (non-persisted) pageshow alone", async () => {
    signedIn = ADMIN;
    renderAt("/projects");
    await screen.findByRole("heading", { level: 1, name: "Projects" });

    act(() => {
      firePageShow(false);
    });

    expect(screen.getByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument();
    expect(screen.queryByText(/checking your session/i)).not.toBeInTheDocument();
  });
});

describe("a sign-out that fails, through the real shell", () => {
  /** Open the account menu and press Sign out. */
  async function signOut(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
  }

  it("still shows the failure after reconciliation remounts the shell", async () => {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    // The reconciliation is held open, so the gate — which unmounts the shell
    // that raised the error — is observable.
    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });

    const user = userEvent.setup();
    await signOut(user);

    await waitFor(() =>
      expect(screen.getByText(/checking your session/i)).toBeInTheDocument(),
    );
    expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();

    // The session is still live, so a fresh shell mounts — and it has to carry
    // the explanation the signed-in user is owed.
    await act(async () => {
      release();
    });
    expect(await screen.findByRole("heading", { level: 1, name: "Team" })).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);
    expect(loc()).toBe("/team");
  });

  it("lets the user dismiss the failure", async () => {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    const user = userEvent.setup();
    await signOut(user);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/could not sign out/i);

    await user.click(screen.getByRole("button", { name: /dismiss/i }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("clears the failure once a later sign-out succeeds", async () => {
    signedIn = ADMIN;
    logoutFails = true;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    const user = userEvent.setup();
    await signOut(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not sign out/i);

    logoutFails = false;
    await signOut(user);
    await waitFor(() => expect(loc()).toBe("/login"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("a sign-in that fails, through the real router", () => {
  /** Fill the form from scratch and submit it. */
  async function attemptSignIn(user: ReturnType<typeof userEvent.setup>) {
    await user.clear(screen.getByLabelText("Username"));
    await user.clear(screen.getByLabelText("Password"));
    await user.type(screen.getByLabelText("Username"), "synth_admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
  }

  it.each([
    ["a 401", () => json(401, { detail: "Invalid credentials" }), "Invalid username or password."],
    [
      "a 403 for a disabled account",
      () => json(403, { detail: "Account is disabled" }),
      "This account is disabled. Contact an administrator.",
    ],
    [
      "a 429",
      () => json(429, { detail: "Too many login attempts from 10.0.0.4" }),
      "Too many attempts — please wait a minute before trying again.",
    ],
  ])("reports %s on the form it was typed into", async (_label, failure, message) => {
    loginFailure = failure;
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    const user = userEvent.setup();
    await attemptSignIn(user);

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByLabelText("Username")).toBeInTheDocument();
    expect(loc()).toBe("/login");
  });

  it.each([
    ["a 500", () => json(500, { detail: "Login exploded" })],
    [
      "a 2xx that is not a session",
      () => json(200, { data: { display_name: "No username" }, meta: {}, error: null }),
    ],
  ])("still reports %s after reconciliation remounts the form", async (_label, failure) => {
    loginFailure = failure;
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    // Neither outcome proves the cookie was never written, so the provider
    // reconciles behind the loading gate — which unmounts the form that asked.
    // Holding GET /session open makes that window observable.
    let release: () => void = () => {};
    sessionDelay = new Promise<void>((resolve) => {
      release = resolve;
    });

    const user = userEvent.setup();
    await attemptSignIn(user);

    await waitFor(() => expect(screen.getByText(/checking your session/i)).toBeInTheDocument());
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();

    // No session was minted, so the form comes back — and it has to carry the
    // explanation the visitor is owed, not a blank slate.
    await act(async () => {
      release();
    });
    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Something went wrong. Please try again.",
    );
    expect(loc()).toBe("/login");
  });

  it("clears the failure on dismiss, and on the attempt that succeeds", async () => {
    loginFailure = () => json(401, { detail: "Invalid credentials" });
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    const user = userEvent.setup();
    await attemptSignIn(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");

    await user.click(screen.getByRole("button", { name: /dismiss/i }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());

    // A failure again, then the attempt that works: no stale alert may survive.
    await attemptSignIn(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");

    loginFailure = null;
    await attemptSignIn(user);
    await waitFor(() => expect(loc()).toBe("/"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* R5 regressions — each one reproduces a round-4 finding through the router.   */
/* -------------------------------------------------------------------------- */

describe("R5-C1/I1: the gate between a settled session probe and a queued mutation", () => {
  it("keeps the protected view hidden while a logout waits behind a probe that already answered", async () => {
    signedIn = ADMIN;
    renderAt("/team");
    await screen.findByRole("heading", { level: 1, name: "Team" });

    // A persisted restore starts a GET /session that is held open...
    const probe = deferred<Response>();
    sessionQueue = [() => probe.promise];
    act(() => {
      firePageShow(true);
    });
    expect(screen.getByText(/checking your session/i)).toBeInTheDocument();
    await waitFor(() => expect(sessionCalls()).toBe(2));

    // ...and a sign-out queues behind it. The shell is behind the gate, so the
    // account menu is not on screen: this is the provider the menu would call.
    const pendingLogout = deferred<void>();
    logoutDelay = pendingLogout.promise;
    let logoutDone!: Promise<unknown>;
    act(() => {
      logoutDone = authProbe.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });

    // The probe answers with a valid user — honest, the logout POST has not
    // been sent yet — but the sign-out it is holding up is still outstanding.
    await act(async () => {
      probe.resolve(json(200, { data: ADMIN, meta: {}, error: null }));
    });

    // This is the interval the round-4 build reopened: protected content must
    // not come back between the probe settling and the logout completing.
    expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();
    expect(screen.getByText(/checking your session/i)).toBeInTheDocument();
    expect(loc()).toBe("/team");
    expect(logoutPosts()).toBe(1);

    // Only the sign-out itself may move the router on. The shell is not what
    // asked for it here, so it is RequireSession that redirects — with `next`.
    await act(async () => {
      pendingLogout.resolve();
      await logoutDone;
    });
    await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/team")}`));
    expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();
  });
});

describe("R5-C1: preview mode may not absorb a real session's sign-out", () => {
  it("still sends POST /logout after an unreachable probe, a pending login and a preview attempt", async () => {
    // The mount probe is a gateway failure, so the screen offers preview.
    sessionQueue = [() => json(502, { detail: "Bad gateway" })];
    renderAt("/login");
    await screen.findByText("MOCKED");
    expect(screen.getByRole("button", { name: /continue in preview/i })).toBeEnabled();

    // A real sign-in is submitted and held open.
    const pendingLogin = deferred<Response>();
    loginQueue = [() => pendingLogin.promise];
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Username"), "synth_admin");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/auth/login"))).toBe(true),
    );

    // While it is pending, preview is asked for and then a sign-out. Preview
    // must not take over the session the login is minting, and the sign-out
    // must not take preview's shortcut past the server.
    act(() => {
      authProbe.loginAsMockedPreview();
    });
    let logoutDone!: Promise<unknown>;
    act(() => {
      logoutDone = authProbe.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });

    await act(async () => {
      pendingLogin.resolve(json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null }));
      signedIn = ADMIN;
    });
    await act(async () => {
      await logoutDone;
    });

    // The real session was revoked on the server, not just forgotten locally.
    expect(logoutPosts()).toBe(1);
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    expect(screen.queryByRole("heading", { level: 1, name: "Home" })).not.toBeInTheDocument();

    // ...so a page restored from the bfcache cannot bring it back either.
    await act(async () => {
      firePageShow(true);
    });
    await waitFor(() => expect(loc()).toMatch(/^\/login/));
    expect(screen.queryByRole("heading", { level: 1, name: "Home" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1, name: "Team" })).not.toBeInTheDocument();
  });
});

describe("R5-I2: a bfcache restore raised mid-check forces a fresh GET /session", () => {
  it.each([
    [
      "succeeded",
      () => json(200, { data: ADMIN, meta: {}, error: null }),
    ],
    ["failed", () => json(502, { detail: "Bad gateway" })],
  ])("re-asks the server when the older response %s", async (_label, older) => {
    signedIn = ADMIN;
    renderAt("/projects");
    await screen.findByRole("heading", { level: 1, name: "Projects" });

    // A direct refresh is already running...
    const first = deferred<Response>();
    sessionQueue = [() => first.promise];
    act(() => {
      void authProbe.refreshSession();
    });
    await waitFor(() => expect(sessionCalls()).toBe(2));

    // ...when a persisted restore asks for another check and hides the view.
    act(() => {
      firePageShow(true);
    });
    expect(screen.getByText(/checking your session/i)).toBeInTheDocument();
    const callsBefore = sessionCalls();

    // The session is revoked, then the older response lands. It answers the ask
    // that preceded the restore, so it may not retire the restore's: a fresh
    // GET /session has to run before the view may be trusted again.
    signedIn = null;
    await act(async () => {
      first.resolve(older());
    });

    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();
    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));

    // Authentication may not be restored from the pre-pageshow response.
    await waitFor(() => expect(loc()).toBe(`/login?next=${encodeURIComponent("/projects")}`));
    expect(screen.queryByRole("heading", { level: 1, name: "Projects" })).not.toBeInTheDocument();
  });
});

describe("R5-I3: login feedback across queued attempts", () => {
  it("clears an earlier rejection once a later queued login settles, and keeps it cleared after sign-out", async () => {
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    // Login A is in flight when login B queues behind it.
    const pendingA = deferred<Response>();
    loginQueue = [() => pendingA.promise];
    let aDone!: Promise<unknown>;
    act(() => {
      aDone = authProbe.login("synth_admin", "wrong").then(
        () => null,
        (error: unknown) => error,
      );
    });
    let bDone!: Promise<unknown>;
    act(() => {
      bDone = authProbe.login("synth_admin", "pw").then(
        () => null,
        (error: unknown) => error,
      );
    });

    // A is rejected after B asked for its error to be cleared...
    await act(async () => {
      pendingA.resolve(json(401, { detail: "Invalid credentials" }));
    });
    expect(await aDone).toBeInstanceOf(ApiError);

    // ...and B then succeeds, reconciled by GET /session.
    await act(async () => {
      expect(await bDone).toBeNull();
    });
    await waitFor(() => expect(loc()).toBe("/"));
    expect(await screen.findByRole("heading", { level: 1, name: "Home" })).toBeInTheDocument();
    // The superseded failure must not be waiting in the provider.
    expect(authProbe.loginError).toBeNull();

    // A clean sign-out brings the form back — with no stale rejection on it.
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
    await waitFor(() => expect(loc()).toBe("/login"));
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText("Invalid username or password.")).not.toBeInTheDocument();
  });

  it("keeps the rejection of a login that failed after an earlier one succeeded", async () => {
    renderAt("/login");
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });

    // A succeeds; B queues behind it and is rejected. The server did not keep
    // A's cookie, so the reconciliation lands signed out and the form returns.
    const pendingA = deferred<Response>();
    loginQueue = [
      () => pendingA.promise,
      () => json(401, { detail: "Invalid credentials" }),
    ];
    let aDone!: Promise<unknown>;
    act(() => {
      aDone = authProbe.login("synth_admin", "pw").then(
        () => null,
        (error: unknown) => error,
      );
    });
    let bDone!: Promise<unknown>;
    act(() => {
      bDone = authProbe.login("synth_admin", "wrong").then(
        () => null,
        (error: unknown) => error,
      );
    });

    sessionQueue = [() => json(401, { detail: "Not authenticated" })];
    await act(async () => {
      pendingA.resolve(json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null }));
    });
    expect(await aDone).toBeNull();
    await act(async () => {
      expect(await bDone).toBeInstanceOf(ApiError);
    });

    // The later failure is the current one, so it has to survive A's success.
    await screen.findByRole("heading", { level: 1, name: "Sign in to Sigma" });
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");
    expect(loc()).toBe("/login");
  });
});

describe("Admin role gating", () => {
  it("hides Admin and shows generic not-found on /admin for a non-admin", async () => {
    signedIn = VIEWER;
    renderAt("/admin");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(loc()).toBe("/admin");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    expect(screen.queryByRole("menuitem", { name: /admin/i })).not.toBeInTheDocument();
  });

  it("shows Admin to an admin", async () => {
    signedIn = ADMIN;
    renderAt("/admin");
    expect(await screen.findByRole("heading", { level: 1, name: "Admin" })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /synthetic/i }));
    expect(screen.getByRole("menuitem", { name: /admin/i })).toBeInTheDocument();
  });
});

describe("safeNextPath", () => {
  it.each([
    ["/projects", "/projects"],
    ["/projects/demo?tab=x#y", "/projects/demo?tab=x#y"],
    ["//evil.com", "/"],
    ["https://evil.com", "/"],
    ["/\\evil.com", "/"],
    ["//evil.com/path", "/"],
    ["/login", "/"],
    [null, "/"],
  ])("%s -> %s", (input, expected) => {
    expect(safeNextPath(input as string | null)).toBe(expected);
  });
});

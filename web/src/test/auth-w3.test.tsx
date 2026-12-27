/** W3 regressions: real provider/router/shell; MOCKED transport and pageshow. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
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
/** Reproduce an unconfirmed logout whose reconciliation finds absence. */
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
      : json(200, { data: null, meta: {}, error: null });
  }
  if (url.includes("/auth/login") && method === "POST") {
    const override = loginQueue.shift();
    if (override) return override();
    signedIn = ADMIN;
    return json(200, { data: { ...ADMIN, csrf_token: "csrf-synth" }, meta: {}, error: null });
  }
  if (url.includes("/auth/logout") && method === "POST") {
    if (logoutFails) {
      signedIn = null;
      return json(401, { detail: "Not authenticated" });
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

function renderAt(path: string) {
  const router = createMemoryRouter(
    appRoutes,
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

beforeEach(() => {
  window.localStorage.clear();
  signedIn = ADMIN;
  logoutFails = false;
  sessionQueue = [];
  loginQueue = [];
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  setCsrfToken(null);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.useRealTimers();
  setCsrfToken(null);
});

async function signOut() {
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /synthetic admin|preview/i }));
  await user.click(screen.getByRole("menuitem", { name: /sign out/i }));
}

it("I1 revokes a shared-cookie session created by another tab after preview entry", async () => {
  vi.stubEnv("VITE_MOCK_AUTH", "true");
  signedIn = null;
  const { router } = renderAt("/login");
  await waitFor(() => expect(authProbe.status).toBe("unauthenticated"));
  await userEvent.click(screen.getByRole("button", { name: /continue in preview/i }));
  await screen.findByRole("heading", { name: "Home" });
  signedIn = ADMIN; // Another tab signs in without notifying this provider.
  await signOut();
  await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
  expect(logoutPosts()).toBe(1);
  expect(signedIn).toBeNull();
});

describe.each(["fetch", "body"] as const)("I2 hung session %s", (phase) => {
  it("aborts promptly on logout and ignores a late authenticated response", async () => {
    const { router } = renderAt("/");
    await screen.findByRole("heading", { name: "Home" });
    const pending = deferred<Response>();
    const body = deferred<unknown>();
    const jsonRead = vi.fn(() => body.promise);
    sessionQueue.push(() => phase === "fetch" ? pending.promise : {
      ok: true, status: 200, headers: new Headers(), json: jsonRead,
    } as unknown as Response);
    let refresh!: Promise<unknown>;
    await act(async () => { refresh = authProbe.refreshSession(); });
    if (phase === "body") expect(jsonRead).toHaveBeenCalledOnce();
    const signal = fetchMock.mock.calls[fetchMock.mock.calls.length - 1]?.[1]?.signal;
    let done!: Promise<void>;
    await act(async () => { done = authProbe.logout(); });
    await waitFor(() => expect(logoutPosts()).toBe(1));
    expect(signal?.aborted).toBe(true);
    await act(async () => { await done; await refresh; });
    expect(router.state.location.pathname).toBe("/login");
    await act(async () => {
      pending.resolve(json(200, { data: ADMIN, meta: {}, error: null }));
      body.resolve({ data: ADMIN, meta: {}, error: null });
    });
    expect(authProbe.status).toBe("unauthenticated");
    expect(authProbe.user).toBeNull();
  });

  it("bounds a session check even without a logout request", async () => {
    renderAt("/");
    await screen.findByRole("heading", { name: "Home" });
    sessionQueue.push(() => phase === "fetch" ? new Promise<Response>(() => {}) : {
      ok: true, status: 200, headers: new Headers(), json: () => new Promise(() => {}),
    } as unknown as Response);
    vi.useFakeTimers();
    await act(async () => { void authProbe.refreshSession(); });
    const signal = fetchMock.mock.calls[fetchMock.mock.calls.length - 1]?.[1]?.signal;
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(signal?.aborted).toBe(true);
    expect(authProbe.status).toBe("unavailable");
    expect(authProbe.serverSession).toBe("unknown");
  });
});

it("I3 conceals protected DOM during pageshow dispatch and before the revalidation fetch", async () => {
  renderAt("/");
  await screen.findByRole("heading", { name: "Home" });
  const pending = deferred<Response>();
  let presentInsideFetch: boolean | undefined;
  sessionQueue.push(() => {
    presentInsideFetch = !!screen.queryByRole("heading", { name: "Home" });
    return pending.promise;
  });
  let presentAfterDispatch: boolean | undefined;
  await act(async () => {
    const event = new Event("pageshow");
    Object.defineProperty(event, "persisted", { value: true });
    window.dispatchEvent(event);
    presentAfterDispatch = !!screen.queryByRole("heading", { name: "Home" });
    await Promise.resolve();
  });
  expect(presentAfterDispatch).toBe(false);
  expect(presentInsideFetch).toBe(false);
  await act(async () => { pending.resolve(json(200, { data: null, meta: {}, error: null })); });
});

it("I4 clears cached queries when shell logout rejects but reconciliation confirms absence", async () => {
  const { router, queryClient } = renderAt("/");
  await screen.findByRole("heading", { name: "Home" });
  queryClient.setQueryData(["previous-user"], "synthetic private marker");
  logoutFails = true;
  await signOut();
  await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
  expect(sessionCalls()).toBe(2);
  expect(queryClient.getQueryCache().getAll()).toEqual([]);
  expect(authProbe.logoutError).toMatch(/could not sign out/i);
});

it.each([false, true])("I4 clears cached queries on session-expiry revalidation (preview=%s)", async (preview) => {
  vi.stubEnv("VITE_MOCK_AUTH", "true");
  const { router, queryClient } = renderAt("/");
  await screen.findByRole("heading", { name: "Home" });
  if (preview) act(() => { authProbe.loginAsMockedPreview(); });
  queryClient.setQueryData(["previous-user"], "synthetic private marker");
  signedIn = null;
  await act(async () => { await authProbe.refreshSession(); });
  await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
  expect(queryClient.getQueryCache().getAll()).toEqual([]);
});

it("I2 defers queued reads until after revocation and still answers their revalidation asks", async () => {
  renderAt("/");
  await screen.findByRole("heading", { name: "Home" });
  sessionQueue.push(() => new Promise<Response>(() => {}));
  await act(async () => { void authProbe.refreshSession(); });
  const reconciliation = deferred<Response>();
  let postsWhenNextReadStarts = -1;
  sessionQueue.push(() => {
    postsWhenNextReadStarts = logoutPosts();
    return reconciliation.promise;
  });
  await act(async () => {
    // This check is queued behind the hung one, before the logout request.
    void authProbe.refreshSession();
    void authProbe.logout();
  });
  await waitFor(() => expect(postsWhenNextReadStarts).toBe(1));
  expect(authProbe.status).toBe("loading");
  await act(async () => {
    reconciliation.resolve(json(200, { data: null, meta: {}, error: null }));
  });
  expect(authProbe.status).toBe("unauthenticated");
});

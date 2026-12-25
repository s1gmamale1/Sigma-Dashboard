import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, setCsrfToken } from "../lib/api";
import { AuthProvider, useAuth, type AuthContextValue } from "../lib/auth";

/**
 * Mocks mirror the shape used by api.test.ts and login.test.tsx: a bare object
 * carrying `json()` and an empty Headers, so "no content-type header" stays the
 * representative unit-test case.
 */
function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers(headers),
    json: async () => body,
  } as unknown as Response;
}

/** A 2xx whose body is not JSON at all (an HTML error/login page, say). */
function htmlResponse(status: number) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "text/html; charset=utf-8" }),
    json: async () => {
      throw new SyntaxError("Unexpected token <");
    },
  } as unknown as Response;
}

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

/** Dispatch a bfcache restore. jsdom's Event has no `persisted`, so we add it. */
function firePageShow(persisted: boolean) {
  const event = new Event("pageshow");
  Object.defineProperty(event, "persisted", { value: persisted });
  window.dispatchEvent(event);
}

const ADMIN = {
  username: "synth_admin",
  display_name: "Synthetic Admin",
  role: "admin",
  must_change_password: false,
};

const SESSION_OK = () => jsonResponse(200, { data: ADMIN, meta: null, error: null });
const SESSION_401 = () => jsonResponse(401, { detail: "Not authenticated" });
const LOGOUT_OK = () =>
  jsonResponse(200, { data: { logged_out: true }, meta: { request_id: "req-logout" }, error: null });

let sessionHandler: () => Response | Promise<Response> = SESSION_OK;
let logoutHandler: () => Response | Promise<Response> = LOGOUT_OK;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) return sessionHandler();
  if (url.includes("/auth/logout") && method === "POST") return logoutHandler();
  return jsonResponse(404, { detail: "Not found" });
});

let auth!: AuthContextValue;

function Probe() {
  auth = useAuth();
  return (
    <dl>
      <dt>status</dt>
      <dd data-testid="status">{auth.status}</dd>
      <dt>user</dt>
      <dd data-testid="user">{auth.user?.username ?? "none"}</dd>
      <dt>csrf</dt>
      <dd data-testid="csrf">{auth.csrfToken ?? "none"}</dd>
    </dl>
  );
}

function clearCookies() {
  for (const part of document.cookie.split(";")) {
    const name = part.split("=")[0]?.trim();
    if (name) document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/`;
  }
}

/** Mount the provider signed in, with a readable sigma_csrf cookie in place. */
async function mountSignedIn() {
  document.cookie = "sigma_csrf=cookie-token";
  render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  );
  await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("authenticated"));
  expect(screen.getByTestId("csrf")).toHaveTextContent("cookie-token");
}

const statusText = () => screen.getByTestId("status").textContent;
const userText = () => screen.getByTestId("user").textContent;
const csrfText = () => screen.getByTestId("csrf").textContent;

beforeEach(() => {
  fetchMock.mockClear();
  sessionHandler = SESSION_OK;
  logoutHandler = LOGOUT_OK;
  vi.stubGlobal("fetch", fetchMock);
  clearCookies();
  setCsrfToken(null);
});

afterEach(() => {
  vi.unstubAllGlobals();
  clearCookies();
  setCsrfToken(null);
});

describe("logout vs refreshSession races", () => {
  it("stays signed out when a refresh started before logout resolves after it", async () => {
    await mountSignedIn();

    // GET /session is in flight before logout() is ever called.
    const pendingSession = deferred<Response>();
    sessionHandler = () => pendingSession.promise;
    let refreshDone!: Promise<unknown>;
    act(() => {
      refreshDone = auth.refreshSession();
    });

    // logout() runs to completion while that probe is still pending.
    await act(async () => {
      await auth.logout();
    });
    expect(statusText()).toBe("unauthenticated");

    // Only now does the earlier probe answer 200 with a valid user.
    await act(async () => {
      pendingSession.resolve(SESSION_OK());
      await refreshDone;
    });

    expect(statusText()).toBe("unauthenticated");
    expect(userText()).toBe("none");
    expect(csrfText()).toBe("none");
  });

  it("does not let a refresh started during an in-flight logout resurrect the user", async () => {
    await mountSignedIn();

    // POST /logout is pending...
    const pendingLogout = deferred<Response>();
    logoutHandler = () => pendingLogout.promise;
    let logoutDone!: Promise<void>;
    act(() => {
      logoutDone = auth.logout();
    });

    // ...and a session probe is started while it is still in flight.
    const pendingSession = deferred<Response>();
    sessionHandler = () => pendingSession.promise;
    let refreshDone!: Promise<unknown>;
    act(() => {
      refreshDone = auth.refreshSession();
    });

    // POST /logout succeeds: the concurrent probe must not suppress sign-out.
    await act(async () => {
      pendingLogout.resolve(LOGOUT_OK());
      await logoutDone;
    });
    expect(statusText()).toBe("unauthenticated");
    expect(userText()).toBe("none");

    // The probe answers 200 with a valid user afterwards; it must be ignored.
    await act(async () => {
      pendingSession.resolve(SESSION_OK());
      await refreshDone;
    });

    expect(statusText()).toBe("unauthenticated");
    expect(userText()).toBe("none");
    expect(csrfText()).toBe("none");
  });
});

describe("logout response validation", () => {
  it.each([
    ["an HTML 200 page", () => htmlResponse(200)],
    ["a 200 with no { data, meta, error } envelope", () => jsonResponse(200, { logged_out: true })],
    [
      "a 200 envelope that does not confirm the logout",
      () => jsonResponse(200, { data: { logged_out: false }, meta: null, error: null }),
    ],
    [
      "a 200 envelope with null data",
      () => jsonResponse(200, { data: null, meta: null, error: null }),
    ],
    [
      "a 200 text/plain body",
      () => jsonResponse(200, "logged out", { "content-type": "text/plain" }),
    ],
  ])("throws and keeps the user signed in when logout answers %s", async (_label, handler) => {
    await mountSignedIn();
    logoutHandler = handler;

    let caught: unknown;
    await act(async () => {
      caught = await auth.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });

    expect(caught).toBeInstanceOf(ApiError);
    // The server session may still be live, so the UI must not claim success.
    expect(statusText()).toBe("authenticated");
    expect(userText()).toBe("synth_admin");
  });

  it("signs out on a well-formed { data: { logged_out: true } } envelope", async () => {
    await mountSignedIn();
    logoutHandler = LOGOUT_OK;

    await act(async () => {
      await auth.logout();
    });

    expect(statusText()).toBe("unauthenticated");
    expect(userText()).toBe("none");
    expect(csrfText()).toBe("none");
  });

  it("still signs out on 401 — the session is already gone server-side", async () => {
    await mountSignedIn();
    logoutHandler = () => jsonResponse(401, { detail: "Not authenticated" });

    await act(async () => {
      await auth.logout();
    });

    expect(statusText()).toBe("unauthenticated");
    expect(userText()).toBe("none");
    expect(csrfText()).toBe("none");
  });
});

describe("bfcache restore", () => {
  it("drops back to the loading gate while GET /session revalidates", async () => {
    await mountSignedIn();

    const pendingSession = deferred<Response>();
    sessionHandler = () => pendingSession.promise;

    act(() => {
      firePageShow(true);
    });

    // The protected view must be hidden *while* the probe is in flight.
    expect(statusText()).toBe("loading");

    await act(async () => {
      pendingSession.resolve(SESSION_OK());
      await Promise.resolve();
    });

    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
  });

  it("ends up unauthenticated when the restored session is gone", async () => {
    await mountSignedIn();

    const pendingSession = deferred<Response>();
    sessionHandler = () => pendingSession.promise;

    act(() => {
      firePageShow(true);
    });
    expect(statusText()).toBe("loading");

    await act(async () => {
      pendingSession.resolve(SESSION_401());
      await Promise.resolve();
    });

    await waitFor(() => expect(statusText()).toBe("unauthenticated"));
    expect(userText()).toBe("none");
  });

  it("leaves a normal (non-persisted) pageshow alone", async () => {
    await mountSignedIn();
    const callsBefore = fetchMock.mock.calls.length;

    act(() => {
      firePageShow(false);
    });

    expect(statusText()).toBe("authenticated");
    expect(fetchMock.mock.calls.length).toBe(callsBefore);
  });
});

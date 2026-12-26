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

const SESSION_OK = () => jsonResponse(200, { data: ADMIN, meta: {}, error: null });
const SESSION_401 = () => jsonResponse(401, { detail: "Not authenticated" });
const LOGOUT_OK = () =>
  jsonResponse(200, { data: { logged_out: true }, meta: { request_id: "req-logout" }, error: null });
const LOGIN_OK = () =>
  jsonResponse(200, { data: { ...ADMIN, csrf_token: "csrf-fresh" }, meta: {}, error: null });

let sessionHandler: () => Response | Promise<Response> = SESSION_OK;
let logoutHandler: () => Response | Promise<Response> = LOGOUT_OK;
let loginHandler: () => Response | Promise<Response> = LOGIN_OK;

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const method = (init?.method ?? "GET").toUpperCase();
  if (url.includes("/auth/session")) return sessionHandler();
  if (url.includes("/auth/logout") && method === "POST") return logoutHandler();
  if (url.includes("/auth/login") && method === "POST") return loginHandler();
  return jsonResponse(404, { detail: "Not found" });
});

/** How many times GET /session has been asked, so a revalidation is provable. */
const sessionCalls = () =>
  fetchMock.mock.calls.filter(([input]) => String(input).includes("/auth/session")).length;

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

/** Mount the provider signed out, so a login can be raced from a clean slate. */
async function mountSignedOut() {
  sessionHandler = SESSION_401;
  render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  );
  await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("unauthenticated"));
}

const statusText = () => screen.getByTestId("status").textContent;
const userText = () => screen.getByTestId("user").textContent;
const csrfText = () => screen.getByTestId("csrf").textContent;

beforeEach(() => {
  fetchMock.mockClear();
  sessionHandler = SESSION_OK;
  logoutHandler = LOGOUT_OK;
  loginHandler = LOGIN_OK;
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
      () => jsonResponse(200, { data: { logged_out: false }, meta: {}, error: null }),
    ],
    [
      "a 200 envelope with null data",
      () => jsonResponse(200, { data: null, meta: {}, error: null }),
    ],
    [
      "a 200 text/plain body",
      () => jsonResponse(200, "logged out", { "content-type": "text/plain" }),
    ],
    [
      "a 200 that omits the explicit error: null",
      () => jsonResponse(200, { data: { logged_out: true } }),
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
    // The outcome is unknown, so the provider re-asks GET /session; the
    // default handler says the session is still there, so the user stays in.
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
  });

  it('rejects {"data":{"logged_out":true}} with no explicit "error": null', async () => {
    await mountSignedIn();
    // The contract is `{ data, meta, error }`. A body that omits `error`
    // entirely is not a Sigma success envelope, however plausible `data` looks,
    // so the transport must refuse it rather than read it as a logout.
    logoutHandler = () => jsonResponse(200, { data: { logged_out: true } });

    let caught: unknown;
    await act(async () => {
      caught = await auth.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });

    expect(caught).toBeInstanceOf(ApiError);
    expect((caught as ApiError).code).toBe("malformed_response");
    await waitFor(() => expect(statusText()).toBe("authenticated"));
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

describe("a revalidation deferred behind a mutation", () => {
  it.each([
    ["a 500", () => jsonResponse(500, { detail: "Logout exploded" })],
    [
      "a malformed 200",
      () => jsonResponse(200, { data: { logged_out: false }, meta: {}, error: null }),
    ],
    [
      "a 200 with no explicit error: null",
      () => jsonResponse(200, { data: { logged_out: true } }),
    ],
  ])(
    "settles out of the loading gate when the logout it waited on fails with %s",
    async (_label, handler) => {
      await mountSignedIn();

      // POST /logout is pending...
      const pendingLogout = deferred<Response>();
      logoutHandler = () => pendingLogout.promise;
      let logoutDone!: Promise<unknown>;
      act(() => {
        logoutDone = auth.logout().then(
          () => null,
          (error: unknown) => error,
        );
      });

      // ...and the page comes back from the bfcache while it is in flight. The
      // restored view drops behind the gate; the probe is deferred, not raced.
      act(() => {
        firePageShow(true);
      });
      expect(statusText()).toBe("loading");
      const callsBefore = sessionCalls();

      // The logout then fails, so it writes no state of its own. Without the
      // deferred probe the UI would sit in "loading" forever.
      let caught: unknown;
      await act(async () => {
        pendingLogout.resolve(handler());
        caught = await logoutDone;
      });

      expect(caught).toBeInstanceOf(ApiError);
      await waitFor(() => expect(statusText()).toBe("authenticated"));
      expect(userText()).toBe("synth_admin");
      // The gate was closed by a fresh server answer, not by a guess.
      expect(sessionCalls()).toBe(callsBefore + 1);
    },
  );

  it("ends signed out when the deferred probe finds the session gone", async () => {
    await mountSignedIn();

    const pendingLogout = deferred<Response>();
    logoutHandler = () => pendingLogout.promise;
    let logoutDone!: Promise<unknown>;
    act(() => {
      logoutDone = auth.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });

    act(() => {
      firePageShow(true);
    });
    expect(statusText()).toBe("loading");

    // The POST failed but the session died anyway (a proxy ate the response).
    sessionHandler = SESSION_401;
    await act(async () => {
      pendingLogout.resolve(jsonResponse(500, { detail: "Logout exploded" }));
      await logoutDone;
    });

    await waitFor(() => expect(statusText()).toBe("unauthenticated"));
    expect(userText()).toBe("none");
    expect(csrfText()).toBe("none");
  });

  it("keeps a successful login that a bfcache restore raced, without a second probe", async () => {
    await mountSignedOut();

    // POST /login is pending when the page is restored from the bfcache.
    const pendingLogin = deferred<Response>();
    loginHandler = () => pendingLogin.promise;
    let loginDone!: Promise<unknown>;
    act(() => {
      loginDone = auth.login("synth_admin", "pw");
    });

    act(() => {
      firePageShow(true);
    });
    expect(statusText()).toBe("loading");
    const callsBefore = sessionCalls();

    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
    });

    // The restore must not have lapped the pending login: its 200 *is* a fresh
    // server answer, so it is kept rather than silently discarded, and no
    // second GET /session is needed to confirm it.
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
    expect(csrfText()).toBe("csrf-fresh");
    expect(sessionCalls()).toBe(callsBefore);
  });
});

describe("a logout whose outcome is unknown", () => {
  it.each([
    ["a 500", () => jsonResponse(500, { detail: "Logout exploded" })],
    ["a network error", () => Promise.reject(new TypeError("Failed to fetch"))],
    [
      "a 2xx that does not confirm the logout",
      () => jsonResponse(200, { data: { logged_out: false }, meta: {}, error: null }),
    ],
    [
      "a truncated 2xx with no explicit error: null",
      () => jsonResponse(200, { data: { logged_out: true } }),
    ],
    [
      "a 2xx whose envelope has no meta object",
      () => jsonResponse(200, { data: { logged_out: true }, error: null }),
    ],
  ])(
    "re-asks GET /session after %s, holding the loading gate until it answers",
    async (_label, handler) => {
      await mountSignedIn();
      logoutHandler = handler;

      // The reconciliation probe is held open, so the gate is observable.
      const reconcile = deferred<Response>();
      sessionHandler = () => reconcile.promise;
      const callsBefore = sessionCalls();

      let caught: unknown;
      await act(async () => {
        caught = await auth.logout().then(
          () => null,
          (error: unknown) => error,
        );
      });

      // A failed logout still rejects to the caller...
      expect(caught).toBeInstanceOf(ApiError);
      // ...and may not leave the UI asserting anything the server did not say:
      // the POST can have ended the session before its response was lost.
      expect(sessionCalls()).toBe(callsBefore + 1);
      expect(statusText()).toBe("loading");

      // Here the session really was gone, so the gate closes signed out.
      await act(async () => {
        reconcile.resolve(SESSION_401());
        await Promise.resolve();
      });

      await waitFor(() => expect(statusText()).toBe("unauthenticated"));
      expect(userText()).toBe("none");
      expect(csrfText()).toBe("none");
    },
  );

  it("keeps the user signed in when the reconciliation finds the session alive", async () => {
    await mountSignedIn();
    logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });
    const callsBefore = sessionCalls();

    let caught: unknown;
    await act(async () => {
      caught = await auth.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });

    expect(caught).toBeInstanceOf(ApiError);
    expect(sessionCalls()).toBe(callsBefore + 1);
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
  });

  it("replaces a session probe a pageshow started before the logout", async () => {
    await mountSignedIn();

    // A persisted pageshow starts GET /session and it is still in flight...
    const stale = deferred<Response>();
    sessionHandler = () => stale.promise;
    act(() => {
      firePageShow(true);
    });
    expect(statusText()).toBe("loading");
    const callsBefore = sessionCalls();

    // ...when a logout starts — invalidating that probe — and then fails.
    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;
    logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });

    let caught: unknown;
    await act(async () => {
      caught = await auth.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });
    expect(caught).toBeInstanceOf(ApiError);

    // The invalidated probe has to be replaced, not merely dropped, or the
    // loading gate the pageshow closed is never opened again.
    expect(sessionCalls()).toBe(callsBefore + 1);
    expect(statusText()).toBe("loading");

    // The first probe answers late. Its 200 predates the logout attempt, so it
    // must not close the gate.
    await act(async () => {
      stale.resolve(SESSION_OK());
      await Promise.resolve();
    });
    expect(statusText()).toBe("loading");

    // Only the replacement probe settles the state.
    await act(async () => {
      reconcile.resolve(SESSION_401());
      await Promise.resolve();
    });
    await waitFor(() => expect(statusText()).toBe("unauthenticated"));
    expect(userText()).toBe("none");
    expect(csrfText()).toBe("none");
  });
});

describe("a login a probe or a logout overlapped", () => {
  /** The cookie decides: the probe after the mutations is the only authority. */
  const COOKIE_OUTCOMES: ReadonlyArray<
    [string, () => Response | Promise<Response>, string, string]
  > = [
    ["stays signed in when the login's cookie survived", SESSION_OK, "authenticated", "synth_admin"],
    ["signs out when the cookie was cleared", SESSION_401, "unauthenticated", "none"],
  ];

  it("is never raced by a direct refreshSession() while it is in flight", async () => {
    await mountSignedOut();

    const pendingLogin = deferred<Response>();
    loginHandler = () => pendingLogin.promise;
    let loginDone!: Promise<unknown>;
    act(() => {
      loginDone = auth.login("synth_admin", "pw");
    });

    // The probe must be deferred, not fired: GET /session would answer from
    // before the cookie this login is minting, and bumping the request
    // generation would make the login discard its own 200.
    const callsBefore = sessionCalls();
    let refreshDone!: Promise<unknown>;
    act(() => {
      refreshDone = auth.refreshSession();
    });
    await act(async () => {
      await refreshDone;
    });
    expect(sessionCalls()).toBe(callsBefore);

    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
    });

    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
    expect(csrfText()).toBe("csrf-fresh");
  });

  it.each(COOKIE_OUTCOMES)(
    "reconciles when a failed logout landed first and %s",
    async (_label, handler, expectedStatus, expectedUser) => {
      await mountSignedOut();

      // POST /login is in flight...
      const pendingLogin = deferred<Response>();
      loginHandler = () => pendingLogin.promise;
      let loginDone!: Promise<unknown>;
      act(() => {
        loginDone = auth.login("synth_admin", "pw");
      });

      // ...when a logout starts and fails.
      logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });
      const callsBefore = sessionCalls();
      let logoutError: unknown;
      await act(async () => {
        logoutError = await auth.logout().then(
          () => null,
          (error: unknown) => error,
        );
      });
      expect(logoutError).toBeInstanceOf(ApiError);
      // The login still owns the state, so nothing may be asked yet.
      expect(sessionCalls()).toBe(callsBefore);

      sessionHandler = handler;
      await act(async () => {
        pendingLogin.resolve(LOGIN_OK());
        await loginDone;
      });

      // The logout's generation bump discarded the login's 200, so neither
      // mutation can vouch for the state: only the cookie decides.
      expect(sessionCalls()).toBe(callsBefore + 1);
      await waitFor(() => expect(statusText()).toBe(expectedStatus));
      expect(userText()).toBe(expectedUser);
    },
  );

  it.each(COOKIE_OUTCOMES)(
    "reconciles when the login landed first and the logout then failed and %s",
    async (_label, handler, expectedStatus, expectedUser) => {
      await mountSignedOut();

      const pendingLogin = deferred<Response>();
      loginHandler = () => pendingLogin.promise;
      let loginDone!: Promise<unknown>;
      act(() => {
        loginDone = auth.login("synth_admin", "pw");
      });

      const pendingLogout = deferred<Response>();
      logoutHandler = () => pendingLogout.promise;
      let logoutDone!: Promise<unknown>;
      act(() => {
        logoutDone = auth.logout().then(
          () => null,
          (error: unknown) => error,
        );
      });

      const callsBefore = sessionCalls();
      await act(async () => {
        pendingLogin.resolve(LOGIN_OK());
        await loginDone;
      });
      // The logout is still in flight and owns the state: no probe yet.
      expect(sessionCalls()).toBe(callsBefore);

      sessionHandler = handler;
      let logoutError: unknown;
      await act(async () => {
        pendingLogout.resolve(jsonResponse(500, { detail: "Logout exploded" }));
        logoutError = await logoutDone;
      });
      expect(logoutError).toBeInstanceOf(ApiError);

      expect(sessionCalls()).toBe(callsBefore + 1);
      await waitFor(() => expect(statusText()).toBe(expectedStatus));
      expect(userText()).toBe(expectedUser);
    },
  );

  it("reconciles when a successful logout discarded a login still in flight", async () => {
    await mountSignedOut();

    const pendingLogin = deferred<Response>();
    loginHandler = () => pendingLogin.promise;
    let loginDone!: Promise<unknown>;
    act(() => {
      loginDone = auth.login("synth_admin", "pw");
    });

    // The logout completes while the login is still in flight: the UI signs
    // out, but the login's 200 may yet mint a cookie the server keeps.
    await act(async () => {
      await auth.logout();
    });
    expect(statusText()).toBe("unauthenticated");

    const callsBefore = sessionCalls();
    sessionHandler = SESSION_OK;
    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
    });

    expect(sessionCalls()).toBe(callsBefore + 1);
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
  });
});

describe("overlapping logout and login", () => {
  it.each([
    ["signs out when the session cookie did not survive", SESSION_401, "unauthenticated", "none"],
    ["stays signed in when the session cookie survived", SESSION_OK, "authenticated", "synth_admin"],
  ])(
    "revalidates against GET /session and %s",
    async (_label, handler, expectedStatus, expectedUser) => {
      await mountSignedIn();

      // POST /logout is pending...
      const pendingLogout = deferred<Response>();
      logoutHandler = () => pendingLogout.promise;
      let logoutDone!: Promise<void>;
      act(() => {
        logoutDone = auth.logout();
      });

      // ...and a *newer* login completes while it is still in flight.
      await act(async () => {
        await auth.login("synth_admin", "pw");
      });
      expect(statusText()).toBe("authenticated");

      const callsBefore = sessionCalls();
      sessionHandler = handler;

      // The late logout lands. It must not trust the authenticated state it
      // finds (the server may have ended the session the login just minted),
      // and it must not blindly clear it either: only the cookie knows.
      await act(async () => {
        pendingLogout.resolve(LOGOUT_OK());
        await logoutDone;
      });

      expect(sessionCalls()).toBe(callsBefore + 1);
      await waitFor(() => expect(statusText()).toBe(expectedStatus));
      expect(userText()).toBe(expectedUser);
    },
  );
});

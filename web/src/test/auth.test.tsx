import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, setCsrfToken } from "../lib/api";
import { AuthProvider, useAuth, type AuthContextValue } from "../lib/auth";
import { serverAreas } from "./serverFixtures";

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
  // A live session/login payload must carry the server's complete areas map.
  areas: serverAreas("admin"),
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
      <dt>logout error</dt>
      <dd data-testid="logout-error">{auth.logoutError ?? "none"}</dd>
      {/* Stands in for RequireSession: protected content exists only while the
          provider says, in so many words, that the session is confirmed. */}
      {auth.status === "authenticated" && auth.user ? (
        <dd data-testid="protected">Protected content</dd>
      ) : null}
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
const protectedNode = () => screen.queryByTestId("protected");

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
  it("stays signed out when a refresh in flight at logout time answers afterwards", async () => {
    await mountSignedIn();

    // Flush the queue so this is actually an in-flight read, not a queued one.
    const pendingSession = deferred<Response>();
    sessionHandler = () => pendingSession.promise;
    let refreshDone!: Promise<unknown>;
    await act(async () => {
      refreshDone = auth.refreshSession();
    });

    // Revocation aborts that read. Any fresh reconciliation must observe the
    // post-logout cookie, not reuse the old pending response fixture.
    logoutHandler = () => {
      sessionHandler = SESSION_401;
      return LOGOUT_OK();
    };
    await act(async () => {
      await auth.logout();
      await refreshDone;
    });
    expect(statusText()).toBe("unauthenticated");

    // A transport that ignores cancellation may still settle afterwards.
    await act(async () => {
      pendingSession.resolve(SESSION_OK());
    });

    expect(statusText()).toBe("unauthenticated");
    expect(userText()).toBe("none");
    expect(csrfText()).toBe("none");
    expect(protectedNode()).not.toBeInTheDocument();
  });

  it("does not let a refresh asked for during an in-flight logout resurrect the user", async () => {
    await mountSignedIn();

    // POST /logout is pending...
    const pendingLogout = deferred<Response>();
    logoutHandler = () => pendingLogout.promise;
    let logoutDone!: Promise<void>;
    act(() => {
      logoutDone = auth.logout();
    });

    // ...and a session check is asked for while it is still in flight. It is
    // queued behind the logout rather than raced with it, so there is no
    // answer-from-before-the-logout for the UI to be fooled by.
    const callsBefore = sessionCalls();
    let refreshDone!: Promise<unknown>;
    act(() => {
      refreshDone = auth.refreshSession();
    });
    await act(async () => {
      await refreshDone;
    });
    expect(sessionCalls()).toBe(callsBefore);

    // POST /logout succeeds. The ask is still owed and only a settled check may
    // retire it, so the gate stays shut instead of the sign-out being dropped.
    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;
    await act(async () => {
      pendingLogout.resolve(LOGOUT_OK());
      await logoutDone;
    });
    expect(protectedNode()).not.toBeInTheDocument();
    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));

    // The session really is gone, so the fresh answer closes the gate signed out.
    await act(async () => {
      reconcile.resolve(SESSION_401());
      await Promise.resolve();
    });
    await waitFor(() => expect(statusText()).toBe("unauthenticated"));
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

  /**
   * A 401 from POST /logout is *not* an absence transition. It says this call
   * was not authorized — which can equally mean a CSRF rejection, a proxy that
   * never passed the cookie on, or a session that is still very much alive. The
   * only thing that establishes absence is GET /session, so the three cases
   * below are the three answers it can give. (Replaces the round-5 test that
   * signed out on the 401 alone while the fixture's session was still live.)
   */
  describe("a logout answered 401", () => {
    const LOGOUT_401 = () => jsonResponse(401, { detail: "Not authenticated" });

    it("rejects, then lets GET /session confirm the absence", async () => {
      await mountSignedIn();
      logoutHandler = LOGOUT_401;

      // The reconciliation is held open, so the gate is observable.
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

      expect(caught).toBeInstanceOf(ApiError);
      expect(sessionCalls()).toBe(callsBefore + 1);
      expect(statusText()).toBe("loading");

      await act(async () => {
        reconcile.resolve(SESSION_401());
        await Promise.resolve();
      });
      await waitFor(() => expect(statusText()).toBe("unauthenticated"));
      expect(userText()).toBe("none");
      expect(csrfText()).toBe("none");
      expect(auth.serverSession).toBe("confirmed-absent");
    });

    it("keeps the session the 401 could not revoke when the check still finds it", async () => {
      await mountSignedIn();
      logoutHandler = LOGOUT_401;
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
      // The default fixture still holds a live session, so signing out locally
      // over it would have left the server session standing.
      await waitFor(() => expect(statusText()).toBe("authenticated"));
      expect(userText()).toBe("synth_admin");
      expect(auth.serverSession).toBe("confirmed-present");
      expect(screen.getByTestId("logout-error")).toHaveTextContent(/could not sign out/i);
    });

    it("leaves the session unknown when that check is unavailable", async () => {
      await mountSignedIn();
      logoutHandler = LOGOUT_401;
      sessionHandler = () => jsonResponse(502, { detail: "Bad gateway" });

      let caught: unknown;
      await act(async () => {
        caught = await auth.logout().then(
          () => null,
          (error: unknown) => error,
        );
      });

      expect(caught).toBeInstanceOf(ApiError);
      // Settled, and still no answer about the cookie: not "signed out".
      await waitFor(() => expect(statusText()).toBe("unavailable"));
      expect(auth.serverSession).toBe("unknown");
      expect(userText()).toBe("none");
      expect(protectedNode()).not.toBeInTheDocument();
      expect(screen.getByTestId("logout-error")).toHaveTextContent(/could not sign out/i);
    });
  });
});

describe("GET /session outcomes", () => {
  /**
   * The knowledge table, row by row: what the server answered, what the
   * provider may conclude from it, and whether preview is eligible afterwards.
   * Only a 401 and an explicit `{ data: null }` are evidence of absence; an
   * outage leaves knowledge *unknown*, which renders as "unavailable" — never
   * as "signed out".
   */
  it.each([
    ["a valid user", SESSION_OK, "authenticated", "confirmed-present", false],
    [
      "an explicit data: null",
      () => jsonResponse(200, { data: null, meta: {}, error: null }),
      "unauthenticated",
      "confirmed-absent",
      false,
    ],
    [
      "a malformed envelope",
      () => jsonResponse(200, { data: { username: "synth_admin" } }),
      "unavailable",
      "unknown",
      false,
    ],
    [
      "a 2xx whose payload is not a user",
      () => jsonResponse(200, { data: { display_name: "No username" }, meta: {}, error: null }),
      "unavailable",
      "unknown",
      false,
    ],
    ["a 401", SESSION_401, "unauthenticated", "confirmed-absent", false],
    ["a 403", () => jsonResponse(403, { detail: "Forbidden" }), "unavailable", "unknown", false],
    ["a 422", () => jsonResponse(422, { detail: "Unprocessable" }), "unavailable", "unknown", false],
    ["a 429", () => jsonResponse(429, { detail: "Slow down" }), "unavailable", "unknown", false],
    ["a 500", () => jsonResponse(500, { detail: "Boom" }), "unavailable", "unknown", false],
    ["a 502", () => jsonResponse(502, { detail: "Bad gateway" }), "unavailable", "unknown", true],
    ["a 503", () => jsonResponse(503, { detail: "Unavailable" }), "unavailable", "unknown", true],
    ["a 504", () => jsonResponse(504, { detail: "Timeout" }), "unavailable", "unknown", true],
    [
      "a network error",
      () => Promise.reject(new TypeError("Failed to fetch")),
      "unavailable",
      "unknown",
      true,
    ],
  ])(
    "answers %s with the knowledge, status and preview eligibility the table specifies",
    async (_label, handler, expectedStatus, expectedKnowledge, previewOffered) => {
      sessionHandler = handler as () => Response | Promise<Response>;
      render(
        <AuthProvider>
          <Probe />
        </AuthProvider>,
      );

      // Never stuck in loading: every row settles its own sequence.
      await waitFor(() => expect(statusText()).not.toBe("loading"));
      expect(statusText()).toBe(expectedStatus);
      expect(auth.serverSession).toBe(expectedKnowledge);
      // No real user here, so the badge is preview eligibility exactly.
      expect(auth.isMocked).toBe(previewOffered);
      if (expectedStatus === "authenticated") {
        expect(protectedNode()).toBeInTheDocument();
      } else {
        expect(protectedNode()).not.toBeInTheDocument();
      }
    },
  );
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

  it("keeps a successful login a bfcache restore raced, confirmed by the check it asked for", async () => {
    await mountSignedOut();

    // POST /login is pending when the page is restored from the bfcache.
    const pendingLogin = deferred<Response>();
    loginHandler = () => pendingLogin.promise;
    let loginDone!: Promise<unknown>;
    act(() => {
      loginDone = auth.login("synth_admin", "pw");
    });

    const callsBefore = sessionCalls();
    await act(async () => {
      firePageShow(true);
    });
    expect(statusText()).toBe("loading");
    // The restore's ask was coalesced behind the login, not raced with it: a
    // probe alongside the POST would answer from before the cookie it mints.
    expect(sessionCalls()).toBe(callsBefore);

    // The login's cookie is live, so that is what the server reports.
    sessionHandler = SESSION_OK;
    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
    });

    // The restore must not have lapped the pending login: its 200 is kept
    // rather than silently discarded. The restore is still owed a real answer
    // though, and only a settled GET /session retires that — one extra check,
    // which confirms the session rather than guessing at it.
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
    expect(csrfText()).toBe("csrf-fresh");
    expect(sessionCalls()).toBe(callsBefore + 1);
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

  it("replaces a session check a pageshow started before the logout", async () => {
    await mountSignedIn();

    // A persisted pageshow starts GET /session and it is still in flight...
    const first = deferred<Response>();
    sessionHandler = () => first.promise;
    await act(async () => {
      firePageShow(true);
    });
    expect(statusText()).toBe("loading");
    const callsBefore = sessionCalls();

    // ...when a logout is requested. It aborts that check before sending the
    // POST; reconciliation will follow the mutation, never run alongside it.
    const reconcile = deferred<Response>();
    logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });
    let logoutDone!: Promise<unknown>;
    act(() => {
      logoutDone = auth.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });
    expect(sessionCalls()).toBe(callsBefore);

    // The cancelled transport answers late. Its answer must be ignored while
    // the logout runs and fails, leaving reconciliation to decide the state.
    sessionHandler = () => reconcile.promise;
    let caught: unknown;
    await act(async () => {
      first.resolve(SESSION_OK());
      caught = await logoutDone;
    });
    expect(caught).toBeInstanceOf(ApiError);

    // Its outcome is unknown, so the answer the pageshow already got cannot
    // stand: a replacement check runs and the gate stays shut until it answers.
    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
    expect(statusText()).toBe("loading");
    expect(protectedNode()).not.toBeInTheDocument();

    // Only the replacement check settles the state.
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

    // The check must be queued, not fired: GET /session alongside the POST
    // would answer from before the cookie this login is minting.
    const callsBefore = sessionCalls();
    let refreshDone!: Promise<unknown>;
    act(() => {
      refreshDone = auth.refreshSession();
    });
    await act(async () => {
      await refreshDone;
    });
    expect(sessionCalls()).toBe(callsBefore);

    // The login's cookie is live, so that is what the queued check reports.
    sessionHandler = SESSION_OK;
    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
    });

    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
    expect(csrfText()).toBe("csrf-fresh");
    // The ask the caller made is answered by a real check, not by the login.
    expect(sessionCalls()).toBe(callsBefore + 1);
  });

  it.each(COOKIE_OUTCOMES)(
    "reconciles when a logout requested mid-login then fails and %s",
    async (_label, handler, expectedStatus, expectedUser) => {
      await mountSignedOut();

      // POST /login is in flight...
      const pendingLogin = deferred<Response>();
      loginHandler = () => pendingLogin.promise;
      let loginDone!: Promise<unknown>;
      act(() => {
        loginDone = auth.login("synth_admin", "pw");
      });

      // ...when a logout is requested. The queue runs it after the login.
      logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });
      const callsBefore = sessionCalls();
      let logoutDone!: Promise<unknown>;
      act(() => {
        logoutDone = auth.logout().then(
          () => null,
          (error: unknown) => error,
        );
      });
      // Nothing may be asked while the pair is still working.
      expect(sessionCalls()).toBe(callsBefore);

      sessionHandler = handler;
      let logoutError: unknown;
      await act(async () => {
        pendingLogin.resolve(LOGIN_OK());
        await loginDone;
        logoutError = await logoutDone;
      });
      expect(logoutError).toBeInstanceOf(ApiError);

      // The login had a logout queued behind it and the logout's own outcome is
      // unknown, so neither can vouch for the state: only the cookie decides.
      await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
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

  it("reconciles when a successful logout was queued behind a login in flight", async () => {
    await mountSignedOut();

    const pendingLogin = deferred<Response>();
    loginHandler = () => pendingLogin.promise;
    let loginDone!: Promise<unknown>;
    act(() => {
      loginDone = auth.login("synth_admin", "pw");
    });

    // A logout is requested while the login is still in flight. It runs after
    // it and confirms — but the login's cookie may have been minted after the
    // server processed the revoke, so neither answer can be trusted alone.
    let logoutDone!: Promise<void>;
    act(() => {
      logoutDone = auth.logout();
    });

    const callsBefore = sessionCalls();
    sessionHandler = SESSION_OK;
    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
      await logoutDone;
    });

    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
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

      // ...and a *newer* login is requested while it is still in flight. The
      // queue runs it after the logout; its 200 proves a session was minted,
      // not that the server kept it once the revoke had been processed, so the
      // protected view stays behind the gate until GET /session has spoken.
      let loginDone!: Promise<unknown>;
      act(() => {
        loginDone = auth.login("synth_admin", "pw");
      });

      const callsBefore = sessionCalls();
      const reconcile = deferred<Response>();
      sessionHandler = () => reconcile.promise;

      // The logout lands and confirms, then the login runs. Neither may claim
      // the state: only the cookie knows which of the two the server kept.
      await act(async () => {
        pendingLogout.resolve(LOGOUT_OK());
        await logoutDone;
        await loginDone;
      });
      expect(statusText()).toBe("loading");
      expect(protectedNode()).not.toBeInTheDocument();

      await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
      await act(async () => {
        reconcile.resolve(handler());
        await Promise.resolve();
      });
      await waitFor(() => expect(statusText()).toBe(expectedStatus));
      expect(userText()).toBe(expectedUser);
    },
  );
});

describe("an overlapping logout and login hold the protected-view gate", () => {
  /**
   * Both mutations settle while the reconciliation they ask for is still
   * pending. Neither can vouch for the cookie — the logout may have revoked the
   * session the login minted, or the other way round — so protected content has
   * to stay hidden until GET /session answers, in either completion order.
   */
  it("hides protected content until reconciliation answers (logout settles first)", async () => {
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

    const pendingLogin = deferred<Response>();
    loginHandler = () => pendingLogin.promise;
    let loginDone!: Promise<unknown>;
    act(() => {
      loginDone = auth.login("synth_admin", "pw");
    });

    // A persisted restore asks for a probe; it is deferred behind the pair.
    act(() => {
      firePageShow(true);
    });

    // The reconciliation is held open so the gate is observable.
    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;
    const callsBefore = sessionCalls();

    await act(async () => {
      pendingLogout.resolve(LOGOUT_OK());
      await logoutDone;
    });
    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
    });

    expect(sessionCalls()).toBe(callsBefore + 1);
    expect(statusText()).toBe("loading");
    expect(protectedNode()).not.toBeInTheDocument();

    // Here the logout won on the server: the gate closes signed out.
    await act(async () => {
      reconcile.resolve(SESSION_401());
      await Promise.resolve();
    });
    await waitFor(() => expect(statusText()).toBe("unauthenticated"));
    expect(protectedNode()).not.toBeInTheDocument();
    expect(userText()).toBe("none");
  });

  it("hides protected content until reconciliation answers (login requested first)", async () => {
    await mountSignedIn();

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

    act(() => {
      firePageShow(true);
    });

    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;
    const callsBefore = sessionCalls();

    await act(async () => {
      pendingLogin.resolve(LOGIN_OK());
      await loginDone;
    });
    // The logout is still queued, so nothing may be asked yet — and the login's
    // own 200 may not open the gate on its own.
    expect(sessionCalls()).toBe(callsBefore);
    expect(statusText()).toBe("loading");
    expect(protectedNode()).not.toBeInTheDocument();

    await act(async () => {
      pendingLogout.resolve(LOGOUT_OK());
      await logoutDone;
    });

    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
    expect(statusText()).toBe("loading");
    expect(protectedNode()).not.toBeInTheDocument();

    // Here the login's cookie survived, so the gate closes signed in.
    await act(async () => {
      reconcile.resolve(SESSION_OK());
      await Promise.resolve();
    });
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(protectedNode()).toBeInTheDocument();
    expect(userText()).toBe("synth_admin");
  });
});

describe("a login whose failure cannot vouch for the cookie", () => {
  it.each([
    [
      "a malformed 200",
      () => jsonResponse(200, { data: { display_name: "No username" }, meta: {}, error: null }),
    ],
    ["a 2xx that is not JSON at all", () => htmlResponse(200)],
    ["a network error", () => Promise.reject(new TypeError("Failed to fetch"))],
    ["a 500", () => jsonResponse(500, { detail: "Login exploded" })],
  ])(
    "re-asks GET /session after %s rather than assuming no cookie was written",
    async (_label, handler) => {
      await mountSignedOut();
      loginHandler = handler;

      const reconcile = deferred<Response>();
      sessionHandler = () => reconcile.promise;
      const callsBefore = sessionCalls();

      let caught: unknown;
      await act(async () => {
        caught = await auth.login("synth_admin", "pw").then(
          () => null,
          (error: unknown) => error,
        );
      });

      // The caller still learns the login failed...
      expect(caught).toBeInstanceOf(ApiError);
      // ...but the UI may not claim "signed out" over a cookie the server may
      // have written before the answer was lost.
      expect(sessionCalls()).toBe(callsBefore + 1);
      expect(statusText()).toBe("loading");
      expect(protectedNode()).not.toBeInTheDocument();

      await act(async () => {
        reconcile.resolve(SESSION_OK());
        await Promise.resolve();
      });
      await waitFor(() => expect(statusText()).toBe("authenticated"));
      expect(userText()).toBe("synth_admin");
    },
  );

  it.each([
    ["401", 401],
    ["403", 403],
    ["422", 422],
    ["429", 429],
  ])("still settles signed out on a definitive %s with no overlap", async (_label, status) => {
    await mountSignedOut();
    loginHandler = () => jsonResponse(status, { detail: "Rejected" });
    const callsBefore = sessionCalls();

    let caught: unknown;
    await act(async () => {
      caught = await auth.login("synth_admin", "pw").then(
        () => null,
        (error: unknown) => error,
      );
    });

    expect(caught).toBeInstanceOf(ApiError);
    // The server answered the credentials themselves: no cookie was minted, so
    // nothing needs reconciling and the gate must not be left standing.
    expect(sessionCalls()).toBe(callsBefore);
    expect(statusText()).toBe("unauthenticated");
  });

  it("keeps a discarded login's reconciliation when the newer login is rejected", async () => {
    await mountSignedOut();

    // Login A is in flight — awaited so its POST is actually out before the
    // handler below is swapped, since the queue starts an operation a microtask
    // after it is requested.
    const pendingA = deferred<Response>();
    loginHandler = () => pendingA.promise;
    let aDone!: Promise<unknown>;
    await act(async () => {
      aDone = auth.login("synth_admin", "pw");
    });

    // ...when login B is requested, so A can no longer vouch for the state.
    const pendingB = deferred<Response>();
    loginHandler = () => pendingB.promise;
    let bDone!: Promise<unknown>;
    act(() => {
      bDone = auth.login("synth_admin", "wrong").then(
        () => null,
        (error: unknown) => error,
      );
    });

    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;
    const callsBefore = sessionCalls();

    // A succeeds, but B owns the state: A can only record a reconciliation.
    await act(async () => {
      pendingA.resolve(LOGIN_OK());
      await aDone;
    });
    expect(sessionCalls()).toBe(callsBefore);
    expect(statusText()).toBe("loading");

    // B is then rejected. It must not clear A's reconciliation, nor claim
    // signed out while A's cookie may be live.
    let caught: unknown;
    await act(async () => {
      pendingB.resolve(jsonResponse(401, { detail: "Invalid credentials" }));
      caught = await bDone;
    });
    expect(caught).toBeInstanceOf(ApiError);
    expect(sessionCalls()).toBe(callsBefore + 1);
    expect(statusText()).toBe("loading");
    expect(protectedNode()).not.toBeInTheDocument();

    await act(async () => {
      reconcile.resolve(SESSION_OK());
      await Promise.resolve();
    });
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
  });

  it("reconciles a malformed login 200 that an otherwise clean logout overlapped", async () => {
    await mountSignedIn();

    const pendingLogin = deferred<Response>();
    loginHandler = () => pendingLogin.promise;
    let loginDone!: Promise<unknown>;
    act(() => {
      loginDone = auth.login("synth_admin", "pw").then(
        () => null,
        (error: unknown) => error,
      );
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

    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;
    const callsBefore = sessionCalls();

    let caught: unknown;
    await act(async () => {
      pendingLogin.resolve(
        jsonResponse(200, { data: { display_name: "No username" }, meta: {}, error: null }),
      );
      caught = await loginDone;
    });
    expect(caught).toBeInstanceOf(ApiError);
    // The logout still owns the state: the ask is recorded, not raced.
    expect(sessionCalls()).toBe(callsBefore);

    // The logout then confirms, but it cannot retire the login's ask: the
    // malformed 200 may have minted a cookie after the revoke.
    await act(async () => {
      pendingLogout.resolve(LOGOUT_OK());
      await logoutDone;
    });
    expect(sessionCalls()).toBe(callsBefore + 1);
    expect(statusText()).toBe("loading");

    await act(async () => {
      reconcile.resolve(SESSION_OK());
      await Promise.resolve();
    });
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
  });
});

describe("two overlapping sibling logins", () => {
  it.each([
    ["signs in when the server kept a session", SESSION_OK, "authenticated", "synth_admin"],
    ["signs out when it kept none", SESSION_401, "unauthenticated", "none"],
  ])(
    "hold the protected-view gate until GET /session answers, then %s",
    async (_label, handler, expectedStatus, expectedUser) => {
      await mountSignedOut();

      // Login A is in flight when login B is requested, and *both* succeed. A
      // is awaited so its POST is out before the handler is swapped: the queue
      // starts an operation a microtask after it is requested.
      const pendingA = deferred<Response>();
      loginHandler = () => pendingA.promise;
      let aDone!: Promise<unknown>;
      await act(async () => {
        aDone = auth.login("synth_admin", "pw");
      });

      const pendingB = deferred<Response>();
      loginHandler = () => pendingB.promise;
      let bDone!: Promise<unknown>;
      act(() => {
        bDone = auth.login("synth_admin", "pw");
      });

      // The reconciliation is held open, so the gate is observable.
      const reconcile = deferred<Response>();
      sessionHandler = () => reconcile.promise;
      const callsBefore = sessionCalls();

      await act(async () => {
        pendingA.resolve(LOGIN_OK());
        await aDone;
      });
      expect(statusText()).toBe("loading");
      expect(protectedNode()).not.toBeInTheDocument();

      await act(async () => {
        pendingB.resolve(LOGIN_OK());
        await bDone;
      });

      // B's 200 is not an answer about which of the two cookies the server kept,
      // and a check is still owed, so protected content may not appear yet.
      expect(statusText()).toBe("loading");
      expect(protectedNode()).not.toBeInTheDocument();
      await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
      expect(statusText()).toBe("loading");
      expect(protectedNode()).not.toBeInTheDocument();

      await act(async () => {
        reconcile.resolve(handler());
        await Promise.resolve();
      });
      await waitFor(() => expect(statusText()).toBe(expectedStatus));
      expect(userText()).toBe(expectedUser);
    },
  );
});

describe("an owed session check", () => {
  it("survives a later login that is rejected while the check is still open", async () => {
    await mountSignedOut();

    // An uncertain login outcome asks for a reconciliation...
    loginHandler = () => jsonResponse(500, { detail: "Login exploded" });
    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;
    const callsBefore = sessionCalls();

    let firstError: unknown;
    await act(async () => {
      firstError = await auth.login("synth_admin", "pw").then(
        () => null,
        (error: unknown) => error,
      );
    });
    expect(firstError).toBeInstanceOf(ApiError);
    await waitFor(() => expect(sessionCalls()).toBe(callsBefore + 1));
    expect(statusText()).toBe("loading");

    // ...and a second login is requested while that check is still open.
    loginHandler = () => jsonResponse(401, { detail: "Invalid credentials" });
    let secondDone!: Promise<unknown>;
    act(() => {
      secondDone = auth.login("synth_admin", "wrong").then(
        () => null,
        (error: unknown) => error,
      );
    });

    // The check answers with a valid user. Starting it never retired the
    // obligation, so that answer is the one that settles it — the rejected
    // second login may neither discard it nor sign out over the cookie it
    // proves is live (a wrong password does not end a confirmed session).
    await act(async () => {
      reconcile.resolve(SESSION_OK());
      await Promise.resolve();
    });

    let secondError: unknown;
    await act(async () => {
      secondError = await secondDone;
    });
    expect(secondError).toBeInstanceOf(ApiError);

    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(userText()).toBe("synth_admin");
    expect(protectedNode()).toBeInTheDocument();
  });
});

describe("a failed logout's user-visible error", () => {
  it("is retained in the provider so it survives the loading gate", async () => {
    await mountSignedIn();
    logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });

    const reconcile = deferred<Response>();
    sessionHandler = () => reconcile.promise;

    let caught: unknown;
    await act(async () => {
      caught = await auth.logout().then(
        () => null,
        (error: unknown) => error,
      );
    });
    expect(caught).toBeInstanceOf(ApiError);

    // The message is held above the gate, where no unmount can lose it.
    expect(screen.getByTestId("logout-error")).toHaveTextContent(/could not sign out/i);
    expect(statusText()).toBe("loading");

    await act(async () => {
      reconcile.resolve(SESSION_OK());
      await Promise.resolve();
    });
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(screen.getByTestId("logout-error")).toHaveTextContent(/could not sign out/i);
  });

  it("clears on the next successful logout, on a clean login, and on dismiss", async () => {
    await mountSignedIn();
    logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });
    await act(async () => {
      await auth.logout().catch(() => null);
    });
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(screen.getByTestId("logout-error")).toHaveTextContent(/could not sign out/i);

    // Explicit dismissal.
    act(() => {
      auth.clearLogoutError();
    });
    expect(screen.getByTestId("logout-error")).toHaveTextContent("none");

    // A clean login clears it too.
    logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });
    await act(async () => {
      await auth.logout().catch(() => null);
    });
    await waitFor(() => expect(statusText()).toBe("authenticated"));
    expect(screen.getByTestId("logout-error")).toHaveTextContent(/could not sign out/i);
    await act(async () => {
      await auth.login("synth_admin", "pw");
    });
    expect(screen.getByTestId("logout-error")).toHaveTextContent("none");

    // And so does a logout that finally confirms.
    logoutHandler = () => jsonResponse(500, { detail: "Logout exploded" });
    await act(async () => {
      await auth.logout().catch(() => null);
    });
    await waitFor(() => expect(screen.getByTestId("logout-error")).toHaveTextContent(/could not/i));
    logoutHandler = LOGOUT_OK;
    await act(async () => {
      await auth.logout();
    });
    expect(screen.getByTestId("logout-error")).toHaveTextContent("none");
    expect(statusText()).toBe("unauthenticated");
  });
});

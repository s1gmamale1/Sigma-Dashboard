/**
 * Session context for the Sigma platform SPA.
 *
 * ADR 0003: the session lives in an HttpOnly cookie the browser cannot read, so
 * "am I signed in?" is answered by asking the server (`GET .../auth/session`),
 * never by reading a token out of storage.
 *
 * A 401 from that call means the backend is up and we are signed out — that is
 * a *real* unauthenticated state, not a mocked one. `isMocked` is set only when
 * the backend is genuinely unreachable (network failure, 502/503/504) or when
 * `VITE_MOCK_AUTH === "true"`, so the UI can show an honest MOCKED badge. A real
 * login is never faked.
 *
 * Because the cookie is the truth, overlapping calls are settled by asking
 * again rather than by guessing: a revalidation requested while a login or
 * logout is in flight is deferred rather than raced (racing it would also make
 * the mutation discard its own result), and any mutation that cannot vouch for
 * the state it would write — a logout whose outcome is unknown, a logout and a
 * login that overlapped, a successful login whose write was superseded, a login
 * failure that does not prove the cookie was never written — ends on a fresh
 * `GET /session` *behind the loading gate*, so protected views stay hidden
 * until the server has spoken. Only GET /session retires such an ask: one
 * mutation may never clear the reconciliation another one is owed.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { ApiError, apiFetch, getCsrfToken, readCsrfCookie, setCsrfToken } from "./api";
import type { AuthState, AuthUser } from "./types";

const AUTH_BASE = "/api/v1/platform/auth";
const ROLES: ReadonlyArray<AuthUser["role"]> = ["admin", "manager", "viewer", "lead"];
/** Statuses that mean "the API is not answering", as opposed to "you are signed out". */
const UNREACHABLE_STATUSES = new Set([0, 502, 503, 504]);

const MOCK_AUTH_FORCED = import.meta.env.VITE_MOCK_AUTH === "true";

/**
 * Copy for a sign-out that did not go through. It lives here rather than in the
 * shell because the loading gate unmounts the shell while GET /session
 * reconciles, and the signed-in user is still owed the explanation afterwards.
 */
export const LOGOUT_FAILED_MESSAGE = "Could not sign out right now. Please try again.";

export interface AuthContextValue extends AuthState {
  login(username: string, password: string): Promise<AuthUser>;
  logout(): Promise<void>;
  refreshSession(): Promise<AuthUser | null>;
  /** Preview-only sign-in used when the backend is unreachable. Always MOCKED. */
  loginAsMockedPreview(username?: string): void;
  /** Message from the last failed logout, retained across the loading gate. */
  logoutError: string | null;
  /** Dismiss that message; a successful logout or clean login clears it too. */
  clearLogoutError(): void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/* -------------------------------------------------------------------------- */
/* Payload mapping                                                             */
/* -------------------------------------------------------------------------- */

interface SessionPayload {
  id?: string;
  username?: string;
  display_name?: string;
  displayName?: string;
  role?: string;
  permissions?: Record<string, unknown>;
  must_change_password?: boolean;
  csrf_token?: string;
  /** Defensive: some deployments nest the user under `data.user`. */
  user?: SessionPayload;
}

/** Flat `data` is the contract; `data.user` is tolerated defensively. */
function unwrapPayload(payload: SessionPayload | null): SessionPayload | null {
  if (!payload) return null;
  if (payload.user && typeof payload.user === "object") {
    return { ...payload.user, csrf_token: payload.user.csrf_token ?? payload.csrf_token };
  }
  return payload;
}

function toRole(role: string | undefined): AuthUser["role"] {
  return ROLES.find((candidate) => candidate === role) ?? "viewer";
}

function mapUser(payload: SessionPayload | null): AuthUser | null {
  const source = unwrapPayload(payload);
  if (!source || !source.username) return null;
  return {
    // The contract carries no separate id; the username is the stable handle.
    id: source.id ?? source.username,
    username: source.username,
    displayName: source.display_name ?? source.displayName ?? source.username,
    role: toRole(source.role),
    mustChangePassword: Boolean(source.must_change_password),
    isMocked: false,
  };
}

function isUnreachable(error: unknown): boolean {
  return error instanceof ApiError && UNREACHABLE_STATUSES.has(error.status);
}

/**
 * Statuses on which the server answered the *credentials* themselves, so no
 * session cookie can have been written. Everything else a login can fail with —
 * a 5xx, a network error, a 2xx whose body is not a session — may have minted a
 * cookie whose response was lost, and must be settled by asking the server.
 */
const CREDENTIAL_REJECTIONS = new Set([401, 403, 422, 429]);

function provesNoSessionWasWritten(error: unknown): boolean {
  return error instanceof ApiError && CREDENTIAL_REJECTIONS.has(error.status);
}

const SIGNED_OUT: AuthState = {
  user: null,
  status: "unauthenticated",
  isMocked: false,
  csrfToken: null,
};

/* -------------------------------------------------------------------------- */
/* Provider                                                                    */
/* -------------------------------------------------------------------------- */

export function AuthProvider({ children }: { children: ReactNode }) {
  /** Bumped by every auth call; only the newest one may write state. */
  const requestGenRef = useRef(0);
  /** Bumped once per *completed* logout, so a probe can see it was lapped. */
  const logoutEpochRef = useRef(0);
  /** > 0 while a POST /logout is in flight. */
  const logoutPendingRef = useRef(0);
  /** > 0 while a POST /login is in flight. */
  const loginInFlightRef = useRef(0);
  /** Bumped once per completed login, so a late logout cannot clobber it. */
  const loginEpochRef = useRef(0);
  /**
   * A session probe that was asked for while a mutation owned the state (a
   * bfcache restore mid-logout, say). The mutation drains it once it settles,
   * so the loading gate can never be left hanging. A mutation that *can* vouch
   * for the cookie — a confirmed logout, a clean login — answers it outright.
   */
  const deferredProbeRef = useRef(false);
  /**
   * A mutation settled without being able to vouch for the session cookie: a
   * discarded or logout-overlapped login, a logout whose outcome is unknown, a
   * login failure that does not prove the cookie was never written. Only
   * GET /session can retire this, so no other mutation may clear it.
   */
  const cookieCheckRef = useRef(false);
  const [state, setState] = useState<AuthState>({
    user: null,
    status: "loading",
    isMocked: MOCK_AUTH_FORCED,
    csrfToken: null,
  });
  const [logoutError, setLogoutError] = useState<string | null>(null);

  /** A login or logout owns the auth state for as long as it is in flight. */
  const mutationInFlight = useCallback(
    () => logoutPendingRef.current > 0 || loginInFlightRef.current > 0,
    [],
  );

  /** Drop to the loading gate without clobbering an already-loading state. */
  const enterLoadingGate = useCallback(() => {
    setState((previous) =>
      previous.status === "loading" ? previous : { ...previous, status: "loading" },
    );
  }, []);

  /** Is a GET /session answer still owed to somebody? */
  const reconcileOwed = useCallback(
    () => deferredProbeRef.current || cookieCheckRef.current,
    [],
  );

  const clearLogoutError = useCallback(() => setLogoutError(null), []);

  const refreshSession = useCallback(async (): Promise<AuthUser | null> => {
    if (MOCK_AUTH_FORCED) {
      requestGenRef.current += 1;
      deferredProbeRef.current = false;
      cookieCheckRef.current = false;
      setState({ ...SIGNED_OUT, isMocked: true });
      return null;
    }
    // A probe that overlaps a login or logout must not run at all. Its answer
    // would predate the cookie that mutation is writing, and starting it would
    // bump the request generation, making the mutation discard its own result
    // — that is how a successful login used to be dropped. Record the ask
    // instead: whichever mutation is in flight drains it once it settles, so
    // the loading gate is always closed by a real server answer. The null here
    // means "no answer yet", so callers read the provider state, not this.
    if (mutationInFlight()) {
      deferredProbeRef.current = true;
      return null;
    }

    // This call *is* the answer every outstanding ask was waiting for.
    deferredProbeRef.current = false;
    cookieCheckRef.current = false;

    const gen = ++requestGenRef.current;
    const logoutEpoch = logoutEpochRef.current;

    /**
     * A probe that overlapped a logout must never write state: GET /session
     * can have been answered by the backend *before* the logout landed, so its
     * 200 still carries the user whose session is now gone. A mutation that
     * started after this probe bumped the generation; one that completed moved
     * the logout epoch; one still in flight owns the state outright.
     */
    const superseded = () =>
      gen !== requestGenRef.current ||
      mutationInFlight() ||
      logoutEpochRef.current !== logoutEpoch;

    try {
      const { data } = await apiFetch<SessionPayload | null>(`${AUTH_BASE}/session`);
      if (superseded()) return null;
      const user = mapUser(data);
      if (!user) {
        // The server says there is no session, so the token login left in
        // memory is dead too: drop it rather than leave React state and the
        // transport disagreeing about whether we are signed in.
        setCsrfToken(null);
        setState(SIGNED_OUT);
        return null;
      }
      setState({
        user,
        status: "authenticated",
        isMocked: false,
        csrfToken: readCsrfCookie() ?? getCsrfToken(),
      });
      return user;
    } catch (error) {
      if (superseded()) return null;
      // 401 here is a real signed-out state: the backend answered.
      if (!isUnreachable(error)) setCsrfToken(null);
      setState({ ...SIGNED_OUT, isMocked: isUnreachable(error) });
      return null;
    }
  }, [mutationInFlight]);

  /**
   * Run the revalidation a mutation had to postpone. Called once a mutation
   * settles *without* a state it can vouch for: a logout whose outcome is
   * unknown (the server session may be live or already gone), a logout and a
   * login that overlapped (only the server knows which one its cookie ended up
   * reflecting), or a successful login whose state write was superseded. A
   * mutation that is still in flight owns the state, so it drains the flag
   * instead — the last one to settle is the one that asks.
   */
  const drainDeferredRevalidate = useCallback(() => {
    if (!reconcileOwed()) return;
    if (mutationInFlight()) return;
    void refreshSession();
  }, [mutationInFlight, reconcileOwed, refreshSession]);

  useEffect(() => {
    void refreshSession();
  }, [refreshSession]);

  // A page restored from the back/forward cache keeps its old React state.
  // Re-ask the server so a session revoked by logout cannot reappear.
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      // Drop to the loading gate *before* the probe runs: until GET /session
      // confirms the session, the restored protected view is unverified, so
      // RequireSession must hide it instead of trusting the cached render.
      enterLoadingGate();
      // If a login or logout owns the state right now, `refreshSession` defers
      // the ask rather than racing it (probing here would make that mutation
      // discard its own result — a successful login would be silently
      // dropped), and the mutation drains it on settle. Either way this gate is
      // closed by a real server answer.
      void refreshSession();
    };
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, [enterLoadingGate, refreshSession]);

  const login = useCallback(
    async (username: string, password: string): Promise<AuthUser> => {
      const gen = ++requestGenRef.current;
      const logoutEpoch = logoutEpochRef.current;
      const startedDuringLogout = logoutPendingRef.current > 0;
      loginInFlightRef.current += 1;
      /**
       * A logout overlapped this login, in either order. Its 200 proves a
       * session existed, but not that it outlived the revoke the server may
       * have processed afterwards, so only the cookie can settle it.
       */
      const overlappedLogout = () =>
        startedDuringLogout ||
        logoutPendingRef.current > 0 ||
        logoutEpochRef.current !== logoutEpoch;
      try {
        // Login is the endpoint that mints sigma_csrf (ADR 0003), so it cannot require a pre-existing CSRF token.
        const { data } = await apiFetch<SessionPayload | null>(`${AUTH_BASE}/login`, {
          method: "POST",
          body: JSON.stringify({ username, password }),
          skipCsrf: true,
        });

        const source = unwrapPayload(data);
        const user = mapUser(data);
        if (!user) {
          throw new ApiError("Login response was missing the user.", {
            status: 500,
            code: "malformed_login_response",
          });
        }

        // Memory only — the cookie is the source of truth, this is the fallback.
        const token = source?.csrf_token ?? readCsrfCookie();
        // The epoch counts *completed* logins rather than state writes: a late
        // logout has to know a session was minted even when the write below is
        // discarded, or it would sign the UI out over a live cookie.
        loginEpochRef.current += 1;
        const discarded = gen !== requestGenRef.current;
        if (discarded || overlappedLogout()) {
          // Either another mutation superseded this 200 — so the state on
          // screen is not ours and may say signed out while this login's
          // cookie is live — or a logout overlapped it, in which case only the
          // server knows which of the two its cookie ended up reflecting.
          // Reconcile with GET /session once every overlapping mutation has
          // settled instead of dropping a successful login on the floor, and
          // keep protected views hidden until it answers: "authenticated" here
          // would be a guess, and the next session response may well be a 401.
          cookieCheckRef.current = true;
          enterLoadingGate();
          // Keep the minted token as the in-memory fallback all the same: if
          // the reconciliation finds this login's cookie alive, that is the
          // token its writes need, and a dead one only ever earns a 401.
          if (!discarded) setCsrfToken(token ?? null);
        } else {
          setCsrfToken(token ?? null);
          setState({ user, status: "authenticated", isMocked: false, csrfToken: token ?? null });
          // A clean 200 *is* a fresh server answer about this cookie, so it
          // closes a probe a bfcache restore deferred behind it — and the
          // sign-out that failed before it is no longer worth reporting.
          deferredProbeRef.current = false;
          setLogoutError(null);
        }
        return user;
      } catch (error) {
        const discarded = gen !== requestGenRef.current;
        // Only the server answering the credentials proves that no cookie was
        // written. A malformed 2xx, a network error or a 5xx can all have left
        // a live session behind, and so can any failure a logout overlapped —
        // rejecting to the caller is right, assuming "signed out" is not.
        if (provesNoSessionWasWritten(error) && !overlappedLogout()) {
          if (!discarded) {
            if (cookieCheckRef.current) {
              // Another mutation is owed a GET /session whose answer outranks
              // this rejection — a sibling login may have minted a cookie — so
              // hide protected views instead of asserting a signed-out state.
              enterLoadingGate();
            } else {
              setState({ user: null, status: "unauthenticated", isMocked: false, csrfToken: null });
              // This rejection answers a probe deferred behind it: signed out.
              deferredProbeRef.current = false;
            }
          }
          // A discarded rejection writes nothing: the newer mutation owns the
          // state, and this login minted no cookie to reconcile.
        } else {
          cookieCheckRef.current = true;
          enterLoadingGate();
        }
        throw error;
      } finally {
        loginInFlightRef.current -= 1;
        drainDeferredRevalidate();
      }
    },
    [drainDeferredRevalidate, enterLoadingGate],
  );

  const logout = useCallback(async (): Promise<void> => {
    // Invalidate any session probe already in flight: its answer predates us.
    requestGenRef.current += 1;
    const loginEpoch = loginEpochRef.current;

    if (MOCK_AUTH_FORCED || state.isMocked) {
      logoutEpochRef.current += 1;
      deferredProbeRef.current = false;
      cookieCheckRef.current = false;
      setLogoutError(null);
      setCsrfToken(null);
      setState({ ...SIGNED_OUT, isMocked: true });
      return;
    }

    logoutPendingRef.current += 1;
    let sessionEnded = false;
    // Held rather than rethrown from the catch: the deferred-revalidation
    // bookkeeping below has to run on the failing path too, or a bfcache
    // restore that dropped to the loading gate mid-logout stays there forever.
    let failure: unknown = null;
    try {
      // apiFetch attaches X-CSRF-Token for us (cookie, then in-memory token).
      const { data } = await apiFetch<{ logged_out?: boolean } | null>(`${AUTH_BASE}/logout`, {
        method: "POST",
      });
      // A 2xx that does not say `logged_out: true` is not a logout. The server
      // session may still be live, so keep the user signed in and let the
      // caller surface "could not sign out" rather than faking success.
      sessionEnded = data?.logged_out === true;
      if (!sessionEnded) {
        failure = new ApiError("Logout did not confirm that the session was ended.", {
          status: 200,
          code: "malformed_logout_response",
        });
      }
    } catch (error) {
      // A 401 means the session is already gone server-side; any other failure
      // leaves the server session intact, so do not claim logout succeeded.
      if (error instanceof ApiError && error.status === 401) {
        sessionEnded = true;
      } else {
        failure = error;
      }
    } finally {
      logoutPendingRef.current -= 1;
      if (sessionEnded) logoutEpochRef.current += 1;
    }

    // A *newer* login landed while this logout was in flight. Its 200 proves a
    // session existed, but not that it outlived the logout the server may have
    // processed afterwards — so neither "signed in" nor "signed out" can be
    // trusted here.
    // The caller is owed an explanation it can still show after the loading
    // gate below unmounts the view that asked for the sign-out.
    setLogoutError(failure ? LOGOUT_FAILED_MESSAGE : null);

    const lappedByLogin = loginEpochRef.current !== loginEpoch;
    // A login that settled mid-logout without being able to vouch for its own
    // cookie (a malformed 2xx, a lost answer) recorded this. Even a confirmed
    // logout cannot retire it: the server may have written that cookie after
    // processing the revoke.
    if (lappedByLogin || failure || cookieCheckRef.current) {
      // Nothing on hand can vouch for the cookie. Either a login overlapped
      // this logout, or the logout's own outcome is unknown: a network error,
      // a 5xx, or a 2xx that never confirmed `logged_out` — and any of those
      // can still have ended the session server-side before the answer was
      // lost. So hold the loading gate (protected views stay hidden) and let a
      // fresh GET /session say what the cookie is, rather than leaving a stale
      // "authenticated" standing, stranding a probe this logout invalidated,
      // or guessing "signed out" over a session that is still live.
      cookieCheckRef.current = true;
      enterLoadingGate();
    } else {
      // A confirmed end. Logout always wins over a concurrent session probe.
      deferredProbeRef.current = false;
      setCsrfToken(null);
      setState(SIGNED_OUT);
    }
    // The reconciliation runs here, once no mutation is in flight; if a login
    // is still pending it drains the flag instead, when it settles.
    drainDeferredRevalidate();

    if (failure) throw failure;
  }, [drainDeferredRevalidate, enterLoadingGate, state.isMocked]);

  const loginAsMockedPreview = useCallback((username = "preview") => {
    // Preview sign-in is only legitimate when the backend is unreachable or
    // VITE_MOCK_AUTH=true; otherwise it would fake a session the guard trusts.
    if (!MOCK_AUTH_FORCED && !state.isMocked) return;
    requestGenRef.current += 1;
    deferredProbeRef.current = false;
    cookieCheckRef.current = false;
    setLogoutError(null);
    setState({
      user: {
        id: username,
        username,
        displayName: "Preview (MOCKED)",
        role: "viewer",
        mustChangePassword: false,
        isMocked: true,
      },
      status: "authenticated",
      isMocked: true,
      csrfToken: null,
    });
  }, [state.isMocked]);

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login,
      logout,
      refreshSession,
      loginAsMockedPreview,
      logoutError,
      clearLogoutError,
    }),
    [state, login, logout, refreshSession, loginAsMockedPreview, logoutError, clearLogoutError],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used inside an <AuthProvider>.");
  }
  return context;
}

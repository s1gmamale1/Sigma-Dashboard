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
 * logout is in flight is deferred (never raced), and any mutation that cannot
 * vouch for the state it would write — a failed logout, or a logout and a login
 * that overlapped — ends on a fresh `GET /session` instead of a guess.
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

export interface AuthContextValue extends AuthState {
  login(username: string, password: string): Promise<AuthUser>;
  logout(): Promise<void>;
  refreshSession(): Promise<AuthUser | null>;
  /** Preview-only sign-in used when the backend is unreachable. Always MOCKED. */
  loginAsMockedPreview(username?: string): void;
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
   * A revalidation that was asked for while a mutation owned the state (a
   * bfcache restore mid-logout, say). The mutation drains it once it settles,
   * so the loading gate can never be left hanging and no overlapping pair ever
   * settles on a guess about the session cookie.
   */
  const deferredRevalidateRef = useRef(false);
  const [state, setState] = useState<AuthState>({
    user: null,
    status: "loading",
    isMocked: MOCK_AUTH_FORCED,
    csrfToken: null,
  });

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

  const refreshSession = useCallback(async (): Promise<AuthUser | null> => {
    const gen = ++requestGenRef.current;
    const logoutEpoch = logoutEpochRef.current;
    const startedDuringLogout = logoutPendingRef.current > 0;
    // A probe that overlaps a mutation is not allowed to write state (see
    // `superseded` below), so record the ask: whichever mutation is running
    // re-runs it on settle if its own answer turns out not to be trustworthy.
    if (mutationInFlight()) deferredRevalidateRef.current = true;
    if (MOCK_AUTH_FORCED) {
      deferredRevalidateRef.current = false;
      setState({ ...SIGNED_OUT, isMocked: true });
      return null;
    }

    /**
     * A probe that overlapped a logout must never write state: GET /session
     * can have been answered by the backend *before* the logout landed, so its
     * 200 still carries the user whose session is now gone. Both directions
     * are covered — the probe started before the logout (epoch moved) and the
     * probe started while the logout was still in flight.
     */
    const superseded = () =>
      gen !== requestGenRef.current ||
      startedDuringLogout ||
      logoutPendingRef.current > 0 ||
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
   * settles *without* a state it can vouch for: a failed logout (the server
   * session may still be live) or a logout and a login that overlapped (only
   * the server knows which one its cookie ended up reflecting). A mutation
   * that is still in flight owns the state, so it drains the flag instead.
   */
  const drainDeferredRevalidate = useCallback(() => {
    if (!deferredRevalidateRef.current) return;
    if (mutationInFlight()) return;
    deferredRevalidateRef.current = false;
    void refreshSession();
  }, [mutationInFlight, refreshSession]);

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
      if (mutationInFlight()) {
        // A login or logout owns the state right now. Probing here would bump
        // requestGenRef and make that mutation discard its own result (a
        // successful login would be silently dropped), and the probe could not
        // write state anyway. Record the ask; the mutation drains it on settle,
        // so this loading gate is always closed by a real answer.
        deferredRevalidateRef.current = true;
        return;
      }
      void refreshSession();
    };
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, [enterLoadingGate, mutationInFlight, refreshSession]);

  const login = useCallback(
    async (username: string, password: string): Promise<AuthUser> => {
      const gen = ++requestGenRef.current;
      const logoutEpoch = logoutEpochRef.current;
      const startedDuringLogout = logoutPendingRef.current > 0;
      loginInFlightRef.current += 1;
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
        if (gen === requestGenRef.current) {
          loginEpochRef.current += 1;
          setCsrfToken(token ?? null);
          setState({ user, status: "authenticated", isMocked: false, csrfToken: token ?? null });
        }
        // This 200 is a fresh server answer, so it closes any revalidation a
        // bfcache restore deferred — unless a logout overlapped it, in which
        // case the session the login minted may already have been ended and
        // only GET /session can say which side the cookie reflects.
        deferredRevalidateRef.current =
          startedDuringLogout ||
          logoutPendingRef.current > 0 ||
          logoutEpochRef.current !== logoutEpoch;
        return user;
      } catch (error) {
        if (gen === requestGenRef.current) {
          // Never make isMocked sticky: a real 401/403/429 proves the backend is reachable.
          setState({
            user: null,
            status: "unauthenticated",
            isMocked: isUnreachable(error),
            csrfToken: null,
          });
        }
        // A rejected login is an answer too: signed out either way, so nothing
        // is left pending behind the loading gate.
        deferredRevalidateRef.current = false;
        throw error;
      } finally {
        loginInFlightRef.current -= 1;
        drainDeferredRevalidate();
      }
    },
    [drainDeferredRevalidate],
  );

  const logout = useCallback(async (): Promise<void> => {
    // Invalidate any session probe already in flight: its answer predates us.
    requestGenRef.current += 1;
    const loginEpoch = loginEpochRef.current;

    if (MOCK_AUTH_FORCED || state.isMocked) {
      logoutEpochRef.current += 1;
      deferredRevalidateRef.current = false;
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
    // trusted here. Drop to the gate and let GET /session settle it, instead of
    // letting a late logout silently desync React state from the cookie.
    const lappedByLogin = loginEpochRef.current !== loginEpoch;
    if (lappedByLogin) {
      deferredRevalidateRef.current = true;
      enterLoadingGate();
    } else if (!failure) {
      // Logout always wins over a concurrent session probe.
      deferredRevalidateRef.current = false;
      setCsrfToken(null);
      setState(SIGNED_OUT);
    }
    // On a failed logout the state is left as it was, so a revalidation that
    // was deferred (a persisted `pageshow`, say) is the only thing that can
    // close the loading gate.
    drainDeferredRevalidate();

    if (failure) throw failure;
  }, [drainDeferredRevalidate, enterLoadingGate, state.isMocked]);

  const loginAsMockedPreview = useCallback((username = "preview") => {
    // Preview sign-in is only legitimate when the backend is unreachable or
    // VITE_MOCK_AUTH=true; otherwise it would fake a session the guard trusts.
    if (!MOCK_AUTH_FORCED && !state.isMocked) return;
    requestGenRef.current += 1;
    deferredRevalidateRef.current = false;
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
    () => ({ ...state, login, logout, refreshSession, loginAsMockedPreview }),
    [state, login, logout, refreshSession, loginAsMockedPreview],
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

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
  /** Bumped once per completed login, so a late logout cannot clobber it. */
  const loginEpochRef = useRef(0);
  const [state, setState] = useState<AuthState>({
    user: null,
    status: "loading",
    isMocked: MOCK_AUTH_FORCED,
    csrfToken: null,
  });

  const refreshSession = useCallback(async (): Promise<AuthUser | null> => {
    const gen = ++requestGenRef.current;
    const logoutEpoch = logoutEpochRef.current;
    const startedDuringLogout = logoutPendingRef.current > 0;
    if (MOCK_AUTH_FORCED) {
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
      setState({ ...SIGNED_OUT, isMocked: isUnreachable(error) });
      return null;
    }
  }, []);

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
      setState((previous) =>
        previous.status === "loading" ? previous : { ...previous, status: "loading" },
      );
      void refreshSession();
    };
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, [refreshSession]);

  const login = useCallback(
    async (username: string, password: string): Promise<AuthUser> => {
      const gen = ++requestGenRef.current;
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
        throw error;
      }
    },
    [],
  );

  const logout = useCallback(async (): Promise<void> => {
    // Invalidate any session probe already in flight: its answer predates us.
    requestGenRef.current += 1;
    const loginEpoch = loginEpochRef.current;

    if (MOCK_AUTH_FORCED || state.isMocked) {
      logoutEpochRef.current += 1;
      setCsrfToken(null);
      setState({ ...SIGNED_OUT, isMocked: true });
      return;
    }

    logoutPendingRef.current += 1;
    let sessionEnded = false;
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
        throw new ApiError("Logout did not confirm that the session was ended.", {
          status: 200,
          code: "malformed_logout_response",
        });
      }
    } catch (error) {
      // A 401 means the session is already gone server-side; any other failure
      // leaves the server session intact, so do not claim logout succeeded.
      if (!(error instanceof ApiError && error.status === 401)) {
        throw error;
      }
      sessionEnded = true;
    } finally {
      logoutPendingRef.current -= 1;
      if (sessionEnded) logoutEpochRef.current += 1;
    }

    // Logout always wins over a concurrent session probe — only a *newer*
    // login (which proves a fresh session) may keep its state.
    if (loginEpochRef.current === loginEpoch) {
      setCsrfToken(null);
      setState(SIGNED_OUT);
    }
  }, [state.isMocked]);

  const loginAsMockedPreview = useCallback((username = "preview") => {
    // Preview sign-in is only legitimate when the backend is unreachable or
    // VITE_MOCK_AUTH=true; otherwise it would fake a session the guard trusts.
    if (!MOCK_AUTH_FORCED && !state.isMocked) return;
    requestGenRef.current += 1;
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

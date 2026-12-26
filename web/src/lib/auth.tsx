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
 * ## One serialized queue, not a pile of flags
 *
 * Earlier revisions tried to referee overlapping auth calls with generation
 * counters and epochs, and every round a new overlap permutation slipped
 * through. So they are gone. `login()`, `logout()` and every session check —
 * the mount probe, a bfcache revalidation, a reconciliation a mutation is owed
 * — are appended to **one promise chain**, so at most one auth operation is in
 * flight at a time and a later call simply waits its turn. With the operations
 * serialized there is no such thing as a stale answer landing after a newer
 * mutation: the newer mutation had not been sent yet.
 *
 * Two refs carry the whole protocol:
 *
 * - `pendingMutationsRef` — logins and logouts that have been requested but not
 *   settled (queued *or* running). A mutation that settles while this is still
 *   above zero cannot vouch for the state it would write, because another
 *   mutation is about to change it.
 * - `recheckOwedRef` — a fresh `GET /session` answer is owed to somebody: a
 *   bfcache restore asked for one, or a mutation ended without being able to
 *   vouch for the session cookie (an unknown logout outcome, a login failure
 *   that does not prove no cookie was written, a success another operation was
 *   queued behind). It is cleared **only when a session check actually
 *   settles** — never when one merely starts — so an intervening login or
 *   logout cannot discard the obligation. Asks coalesce into a single queued
 *   check, and the mocked paths (where there is no server to ask) are the only
 *   thing besides a settled check that may retire it.
 *
 * While an obligation is outstanding the provider holds `status: "loading"`, so
 * protected views stay hidden until the server has spoken: a login success may
 * only write "authenticated" when nothing else is queued and nothing is owed.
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
  /**
   * Ask the server again. Resolves with the answer when this call is the one
   * that gets to run the check, and with null — "no answer yet" — when an
   * operation was already in flight: the ask then coalesces into a queued
   * re-check, and callers read provider state rather than this return value.
   */
  refreshSession(): Promise<AuthUser | null>;
  /** Preview-only sign-in used when the backend is unreachable. Always MOCKED. */
  loginAsMockedPreview(username?: string): void;
  /** Message from the last failed logout, retained across the loading gate. */
  logoutError: string | null;
  /** Dismiss that message; a successful logout or clean login clears it too. */
  clearLogoutError(): void;
  /**
   * The error the last failed sign-in rejected with, retained across the
   * loading gate for the same reason `logoutError` is: a reconciliation drops
   * the provider to "loading", which unmounts the login form that asked. The
   * raw error is kept rather than copy, so the screen owns its own wording.
   */
  loginError: unknown;
  /** Dismiss that failure; the next attempt and a success clear it too. */
  clearLoginError(): void;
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

/** Before the mount probe answers, nothing is known: the gate starts closed. */
const INITIAL_STATE: AuthState = {
  user: null,
  status: "loading",
  isMocked: MOCK_AUTH_FORCED,
  csrfToken: null,
};

/** Keeps the queue chain alive regardless of how an operation finished. */
const IGNORE = () => undefined;

/* -------------------------------------------------------------------------- */
/* Provider                                                                    */
/* -------------------------------------------------------------------------- */

export function AuthProvider({ children }: { children: ReactNode }) {
  /**
   * Tail of the serialized auth queue. Every login, logout and session check is
   * appended to it, so exactly one of them runs at a time and a later call
   * starts only once the current one has settled.
   */
  const queueRef = useRef<Promise<unknown>>(Promise.resolve());
  /** Logins and logouts requested but not yet settled (queued *or* running). */
  const pendingMutationsRef = useRef(0);
  /** A fresh GET /session answer is owed. Only a *settled* check clears it. */
  const recheckOwedRef = useRef(false);
  /** A check sits in the queue and has not started yet, so asks coalesce. */
  const recheckQueuedRef = useRef(false);

  const [state, setState] = useState<AuthState>(INITIAL_STATE);
  /**
   * The state as the queue last wrote it. Operations run long after the render
   * that started them, so they read decisions off this rather than a closure.
   */
  const stateRef = useRef<AuthState>(INITIAL_STATE);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const [loginError, setLoginError] = useState<unknown>(null);

  const clearLogoutError = useCallback(() => setLogoutError(null), []);
  const clearLoginError = useCallback(() => setLoginError(null), []);

  /** The single writer, so `stateRef` can never drift from what React renders. */
  const writeState = useCallback(
    (next: AuthState | ((previous: AuthState) => AuthState)) => {
      const resolved = typeof next === "function" ? next(stateRef.current) : next;
      stateRef.current = resolved;
      setState(resolved);
    },
    [],
  );

  /** Drop to the loading gate without clobbering an already-loading state. */
  const enterLoadingGate = useCallback(() => {
    writeState((previous) =>
      previous.status === "loading" ? previous : { ...previous, status: "loading" },
    );
  }, [writeState]);

  /**
   * Is anything *else* still outstanding? Each mutation decrements its own
   * entry before asking, so what is left is a sibling that is queued or running
   * plus any session answer still owed.
   */
  const otherWorkPending = useCallback(
    () => pendingMutationsRef.current > 0 || recheckOwedRef.current,
    [],
  );

  /**
   * A session the server itself confirmed is standing. A rejected password does
   * not end such a session, so a credential rejection may not sign it out; a
   * MOCKED preview is not a server-confirmed session and does not count.
   */
  const holdsConfirmedSession = useCallback(
    () =>
      stateRef.current.status === "authenticated" &&
      stateRef.current.user !== null &&
      !stateRef.current.isMocked,
    [],
  );

  /** Append an operation to the queue and hand its result back to the caller. */
  const enqueue = useCallback(<T,>(operation: () => Promise<T>): Promise<T> => {
    const result = queueRef.current.then(() => operation());
    queueRef.current = result.then(IGNORE, IGNORE);
    return result;
  }, []);

  /**
   * The GET that answers "am I signed in?" — the only authority on the session
   * cookie, and the only thing that retires an owed re-check.
   *
   * Its answer is written even when a mutation is queued behind it: that
   * mutation has not been sent yet, so the answer is current, and withholding
   * it is exactly what let a valid session response be thrown away in round 3.
   * The queued mutation then settles the state itself, or asks again.
   */
  const runSessionCheck = useCallback(async (): Promise<AuthUser | null> => {
    if (MOCK_AUTH_FORCED) {
      recheckOwedRef.current = false;
      writeState({ ...SIGNED_OUT, isMocked: true });
      return null;
    }

    try {
      const { data } = await apiFetch<SessionPayload | null>(`${AUTH_BASE}/session`);
      // `loginAsMockedPreview` retires the ask outright — there is no server to
      // answer it — so an answer that arrives afterwards is no longer wanted.
      if (!recheckOwedRef.current) return null;
      recheckOwedRef.current = false;
      const user = mapUser(data);
      if (!user) {
        // The server says there is no session, so the token login left in
        // memory is dead too: drop it rather than leave React state and the
        // transport disagreeing about whether we are signed in.
        setCsrfToken(null);
        writeState(SIGNED_OUT);
        return null;
      }
      writeState({
        user,
        status: "authenticated",
        isMocked: false,
        csrfToken: readCsrfCookie() ?? getCsrfToken(),
      });
      return user;
    } catch (error) {
      if (!recheckOwedRef.current) return null;
      recheckOwedRef.current = false;
      // 401 here is a real signed-out state: the backend answered. A network
      // failure or a 5xx gateway status is "the API is not answering", which is
      // the only thing that may raise the MOCKED badge.
      if (!isUnreachable(error)) setCsrfToken(null);
      writeState({ ...SIGNED_OUT, isMocked: isUnreachable(error) });
      return null;
    }
  }, [writeState]);

  /**
   * Record that a fresh `GET /session` is owed and make sure exactly one check
   * is queued to answer it. Several asks while one is waiting coalesce into that
   * single check; an ask raised while a check is already *running* queues
   * another, because a running check was started before the ask was made.
   *
   * The returned promise is the check's own when this call is what queued it,
   * and resolves to null when the ask coalesced into one already waiting.
   */
  const queueSessionCheck = useCallback((): Promise<AuthUser | null> => {
    recheckOwedRef.current = true;
    if (recheckQueuedRef.current) return Promise.resolve(null);
    recheckQueuedRef.current = true;
    return enqueue(async () => {
      // It is starting now, so a later ask has to queue a check of its own.
      recheckQueuedRef.current = false;
      if (!recheckOwedRef.current) return null;
      return runSessionCheck();
    });
  }, [enqueue, runSessionCheck]);

  const refreshSession = useCallback(async (): Promise<AuthUser | null> => {
    // Whether this call gets to *be* the check depends on what is already in
    // flight: if a mutation owns the queue, or an answer is already owed, this
    // ask coalesces into the queued re-check and the caller gets "no answer
    // yet" (null) and reads provider state, as it does for a deferred probe.
    const busy = pendingMutationsRef.current > 0 || recheckOwedRef.current;
    const answer = queueSessionCheck();
    return busy ? null : answer;
  }, [queueSessionCheck]);

  useEffect(() => {
    void refreshSession();
  }, [refreshSession]);

  // A page restored from the back/forward cache keeps its old React state.
  // Re-ask the server so a session revoked by logout cannot reappear.
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      // Drop to the loading gate *before* the check runs: until GET /session
      // confirms the session, the restored protected view is unverified, so
      // RequireSession must hide it instead of trusting the cached render.
      enterLoadingGate();
      // If an operation owns the queue the ask is coalesced into a re-check that
      // runs once the queue drains; the obligation survives until that check
      // settles, so this gate is always closed by a real server answer.
      void refreshSession();
    };
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, [enterLoadingGate, refreshSession]);

  const login = useCallback(
    (username: string, password: string): Promise<AuthUser> => {
      pendingMutationsRef.current += 1;
      // A fresh attempt supersedes whatever the previous one had to say.
      setLoginError(null);
      return enqueue(async () => {
        let user: AuthUser | null = null;
        let token: string | null = null;
        let failure: unknown = null;
        try {
          // Login is the endpoint that mints sigma_csrf (ADR 0003), so it cannot
          // require a pre-existing CSRF token.
          const { data } = await apiFetch<SessionPayload | null>(`${AUTH_BASE}/login`, {
            method: "POST",
            body: JSON.stringify({ username, password }),
            skipCsrf: true,
          });
          user = mapUser(data);
          if (!user) {
            throw new ApiError("Login response was missing the user.", {
              status: 500,
              code: "malformed_login_response",
            });
          }
          // Memory only — the cookie is the source of truth, this is the fallback.
          token = unwrapPayload(data)?.csrf_token ?? readCsrfCookie() ?? null;
        } catch (error) {
          failure = error;
        }
        // This login has settled: what follows asks about everybody else.
        pendingMutationsRef.current -= 1;

        if (user) {
          // Keep the minted token as the in-memory fallback whatever happens
          // next: if the session that stands at the end is this login's, that
          // is the token its writes need, and a dead one only earns a 401.
          setCsrfToken(token);
          if (otherWorkPending()) {
            // Another mutation is queued behind this one, or a server answer is
            // still owed. This 200 proves a cookie was minted, not that it is
            // the one left standing when the queue drains — "authenticated"
            // here would be a guess, and the session answer may well be a 401.
            // So hold the gate and let GET /session have the last word.
            queueSessionCheck();
            enterLoadingGate();
          } else {
            writeState({ user, status: "authenticated", isMocked: false, csrfToken: token });
            // A clean 200 with nothing else outstanding *is* a fresh server
            // answer about this cookie, and the sign-out that failed before it
            // is no longer worth reporting.
            setLoginError(null);
            setLogoutError(null);
          }
          return user;
        }

        // The caller is owed the rejection, and so is the form — which the gate
        // below may unmount before it can show anything.
        setLoginError(failure);
        if (!provesNoSessionWasWritten(failure) || otherWorkPending()) {
          // Either the failure cannot prove no cookie was written (a malformed
          // 2xx, a network error, a 5xx), or something else is still queued or
          // owed whose answer outranks this rejection. Reconcile behind the
          // gate rather than claiming a signed-out state the server never gave.
          queueSessionCheck();
          enterLoadingGate();
        } else if (!holdsConfirmedSession()) {
          // The server answered the credentials themselves with nothing else in
          // flight: no cookie was minted, so this *is* the signed-out answer.
          setCsrfToken(null);
          writeState(SIGNED_OUT);
        }
        // Otherwise a session the server confirmed is standing, and a rejected
        // password does not end it: leave it alone rather than signing out over
        // a live cookie (and without spending a probe to re-learn that).
        throw failure;
      });
    },
    [
      enqueue,
      enterLoadingGate,
      holdsConfirmedSession,
      otherWorkPending,
      queueSessionCheck,
      writeState,
    ],
  );

  const logout = useCallback((): Promise<void> => {
    pendingMutationsRef.current += 1;
    return enqueue(async () => {
      if (MOCK_AUTH_FORCED || stateRef.current.isMocked) {
        pendingMutationsRef.current -= 1;
        // There is no server session to ask about, so nothing can be owed; a
        // queued check will see the ask retired and step aside.
        recheckOwedRef.current = false;
        setLogoutError(null);
        setCsrfToken(null);
        writeState({ ...SIGNED_OUT, isMocked: true });
        return;
      }

      // Held rather than rethrown from the catch: the bookkeeping below has to
      // run on the failing path too, or a bfcache restore that dropped to the
      // loading gate mid-logout would stay there forever.
      let failure: unknown = null;
      try {
        // apiFetch attaches X-CSRF-Token for us (cookie, then in-memory token).
        const { data } = await apiFetch<{ logged_out?: boolean } | null>(`${AUTH_BASE}/logout`, {
          method: "POST",
        });
        // A 2xx that does not say `logged_out: true` is not a logout. The server
        // session may still be live, so keep the user signed in and let the
        // caller surface "could not sign out" rather than faking success.
        if (data?.logged_out !== true) {
          failure = new ApiError("Logout did not confirm that the session was ended.", {
            status: 200,
            code: "malformed_logout_response",
          });
        }
      } catch (error) {
        // A 401 means the session is already gone server-side; any other failure
        // leaves the server session intact, so do not claim logout succeeded.
        if (!(error instanceof ApiError && error.status === 401)) failure = error;
      }
      pendingMutationsRef.current -= 1;

      // The caller is owed an explanation it can still show after the loading
      // gate below unmounts the view that asked for the sign-out.
      setLogoutError(failure ? LOGOUT_FAILED_MESSAGE : null);

      if (failure || otherWorkPending()) {
        // Nothing on hand can vouch for the cookie: either this logout's own
        // outcome is unknown — a network error, a 5xx, or a 2xx that never
        // confirmed `logged_out`, any of which can still have ended the session
        // before the answer was lost — or another mutation is queued behind it,
        // or an answer is owed that this logout may not retire. Hold the gate
        // (protected views stay hidden) and let a fresh GET /session say what
        // the cookie is, rather than leaving a stale "authenticated" standing
        // or guessing "signed out" over a session that is still live.
        queueSessionCheck();
        enterLoadingGate();
      } else {
        // A confirmed end, with nothing else outstanding.
        setCsrfToken(null);
        writeState(SIGNED_OUT);
      }

      if (failure) throw failure;
    });
  }, [enqueue, enterLoadingGate, otherWorkPending, queueSessionCheck, writeState]);

  const loginAsMockedPreview = useCallback(
    (username = "preview") => {
      // Preview sign-in is only legitimate when the backend is unreachable or
      // VITE_MOCK_AUTH=true; otherwise it would fake a session the guard trusts.
      if (!MOCK_AUTH_FORCED && !stateRef.current.isMocked) return;
      // Nothing server-side is owed to a preview session, and an unreachable
      // backend has no answer to give: retire the ask instead of hanging on it.
      recheckOwedRef.current = false;
      setLogoutError(null);
      setLoginError(null);
      writeState({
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
    },
    [writeState],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login,
      logout,
      refreshSession,
      loginAsMockedPreview,
      logoutError,
      clearLogoutError,
      loginError,
      clearLoginError,
    }),
    [
      state,
      login,
      logout,
      refreshSession,
      loginAsMockedPreview,
      logoutError,
      clearLogoutError,
      loginError,
      clearLoginError,
    ],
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

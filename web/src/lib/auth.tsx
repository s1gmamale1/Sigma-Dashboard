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
 * Three refs carry the whole protocol:
 *
 * - `pendingMutationsRef` — logins and logouts that have been requested but not
 *   settled (queued *or* running). A mutation that settles while this is still
 *   above zero cannot vouch for the state it would write, because another
 *   mutation is about to change it.
 * - `recheckRequestedRef` / `recheckSatisfiedRef` — a monotonic pair, not a
 *   boolean. `requested` counts the asks for a fresh `GET /session` answer: a
 *   bfcache restore made one, or a mutation ended without being able to vouch
 *   for the session cookie (an unknown logout outcome, a login failure that
 *   does not prove no cookie was written, a success another operation was
 *   queued behind). A check captures `requested` as its own `targetSeq` when it
 *   **starts**, and raises `satisfied` to that target when it **settles** — so
 *   an ask raised while a check is already running stays outstanding and forces
 *   a fresh GET, instead of being swallowed by the answer to the question that
 *   preceded it. Only a settled check (or a mocked path, where there is no
 *   server to ask) may advance `satisfied`.
 * - `hasRealSessionRef` — whether an operation may have left a session on the
 *   *server*, tracked separately from the `isMocked` display state. A preview
 *   is not a server session; a login that answered 200 behind the gate is. This
 *   is what decides whether a sign-out must go to `POST /logout`, so a preview
 *   entered next to a real login cannot turn a real sign-out into a local one.
 *
 * ## The loading gate is derived, never written
 *
 * The provider keeps the last answer the server gave as its own state, and the
 * status it *renders* is that answer gated behind the outstanding work:
 *
 *     rendered "loading"  ⟺  pendingMutations > 0 || requested > satisfied
 *
 * So a session check may always record what the server told it — withholding
 * that is what threw away a valid session answer in round 3 — while protected
 * content still stays hidden until every queued mutation has settled and every
 * ask has been answered. A login success may only *show* "authenticated" when
 * nothing else is queued and nothing is owed.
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
  /**
   * Preview-only sign-in used when the backend is unreachable. Always MOCKED,
   * and refused — returning false — while a real login or logout is queued or
   * running, or when a real server session may be standing: a preview must not
   * be able to take over a session only the server can speak for.
   */
  loginAsMockedPreview(username?: string): boolean;
  /**
   * A real login or logout is queued or running. The preview shortcut is
   * disabled while this is true, so it cannot be offered as a way around an
   * authentication attempt that may already have minted a cookie.
   */
  isAuthMutating: boolean;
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
  /** How many fresh `GET /session` answers have been asked for, ever. */
  const recheckRequestedRef = useRef(0);
  /** How far those asks have been answered by a check that actually settled. */
  const recheckSatisfiedRef = useRef(0);
  /** A check sits in the queue and has not started yet, so asks coalesce. */
  const recheckQueuedRef = useRef(false);
  /**
   * An operation may have left a session on the server. Deliberately *not*
   * `!isMocked`: preview is a display state, this is an obligation.
   */
  const hasRealSessionRef = useRef(false);

  const [state, setState] = useState<AuthState>(INITIAL_STATE);
  /**
   * The state as the queue last wrote it. Operations run long after the render
   * that started them, so they read decisions off this rather than a closure.
   */
  const stateRef = useRef<AuthState>(INITIAL_STATE);
  /** The derived gate, mirrored into React state so a change re-renders. */
  const [gateClosed, setGateClosed] = useState(true);
  /** Just the mutation half of it, for screens that stay above the gate. */
  const [isAuthMutating, setIsAuthMutating] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const [loginError, setLoginError] = useState<unknown>(null);
  /** Which login attempt the retained `loginError` belongs to. */
  const loginAttemptRef = useRef(0);
  const loginErrorAttemptRef = useRef(0);

  const clearLogoutError = useCallback(() => setLogoutError(null), []);
  const clearLoginError = useCallback(() => {
    // An explicit dismissal covers every attempt raised so far, so a settling
    // one may not bring its own failure back afterwards.
    loginErrorAttemptRef.current = loginAttemptRef.current;
    setLoginError(null);
  }, []);

  /**
   * Retract login feedback that `attempt` supersedes. A failure belonging to a
   * genuinely *later* attempt outranks this one and is left alone.
   */
  const clearLoginErrorThrough = useCallback((attempt: number) => {
    if (loginErrorAttemptRef.current > attempt) return;
    loginErrorAttemptRef.current = attempt;
    setLoginError(null);
  }, []);

  const recordLoginError = useCallback((attempt: number, failure: unknown) => {
    loginErrorAttemptRef.current = attempt;
    setLoginError(failure);
  }, []);

  /** Is a fresh server answer still owed to somebody? */
  const sessionAnswerOwed = useCallback(
    () => recheckRequestedRef.current > recheckSatisfiedRef.current,
    [],
  );

  /**
   * Recompute the rendered gate from the refs. Protected content may only be
   * rendered once every mutation has settled and every ask has been answered.
   */
  const syncGate = useCallback(() => {
    const mutating = pendingMutationsRef.current > 0;
    setIsAuthMutating(mutating);
    setGateClosed(mutating || sessionAnswerOwed());
  }, [sessionAnswerOwed]);

  /** The single writer, so `stateRef` can never drift from what React renders. */
  const writeState = useCallback(
    (next: AuthState | ((previous: AuthState) => AuthState)) => {
      const resolved = typeof next === "function" ? next(stateRef.current) : next;
      stateRef.current = resolved;
      setState(resolved);
    },
    [],
  );

  /**
   * Answer every outstanding ask locally. Only the mocked paths may do this:
   * there is no server to ask, so holding the gate open would strand the UI.
   */
  const retireSessionAsks = useCallback(() => {
    recheckSatisfiedRef.current = recheckRequestedRef.current;
    syncGate();
  }, [syncGate]);

  /**
   * Is anything *else* still outstanding? Each mutation decrements its own
   * entry before asking, so what is left is a sibling that is queued or running
   * plus any session answer still owed.
   */
  const otherWorkPending = useCallback(
    () => pendingMutationsRef.current > 0 || sessionAnswerOwed(),
    [sessionAnswerOwed],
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
   * `targetSeq` is the ask count as it stood when this check *started*: that is
   * the furthest point its answer can speak for. Anything raised afterwards is
   * a question about a world this GET could not see, and stays outstanding.
   *
   * Its answer is recorded even when a mutation is queued behind it — that
   * mutation has not been sent yet, so the answer is current, and withholding
   * it is exactly what let a valid session response be thrown away in round 3.
   * The *rendered* status stays "loading" regardless, because the gate is
   * derived from that queued mutation, not from what is written here.
   */
  const runSessionCheck = useCallback(
    async (targetSeq: number): Promise<AuthUser | null> => {
      /** Raise the high-water mark: this check has now answered up to target. */
      const settle = () => {
        recheckSatisfiedRef.current = Math.max(recheckSatisfiedRef.current, targetSeq);
        syncGate();
      };
      /**
       * `loginAsMockedPreview` (and a mocked sign-out) answer every ask
       * locally — there is no server to ask — so an answer that lands
       * afterwards is no longer wanted. Nothing else can have advanced the mark
       * past this check, since checks run one at a time.
       */
      const retiredMeanwhile = () => recheckSatisfiedRef.current >= targetSeq;

      if (MOCK_AUTH_FORCED) {
        hasRealSessionRef.current = false;
        retireSessionAsks();
        writeState({ ...SIGNED_OUT, isMocked: true });
        return null;
      }

      try {
        const { data } = await apiFetch<SessionPayload | null>(`${AUTH_BASE}/session`);
        const retired = retiredMeanwhile();
        settle();
        if (retired) return null;
        const user = mapUser(data);
        if (!user) {
          // The server says there is no session, so the token login left in
          // memory is dead too: drop it rather than leave React state and the
          // transport disagreeing about whether we are signed in.
          hasRealSessionRef.current = false;
          setCsrfToken(null);
          writeState(SIGNED_OUT);
          return null;
        }
        hasRealSessionRef.current = true;
        writeState({
          user,
          status: "authenticated",
          isMocked: false,
          csrfToken: readCsrfCookie() ?? getCsrfToken(),
        });
        return user;
      } catch (error) {
        const retired = retiredMeanwhile();
        settle();
        if (retired) return null;
        // 401 here is a real signed-out state: the backend answered. A network
        // failure or a 5xx gateway status is "the API is not answering", which is
        // the only thing that may raise the MOCKED badge.
        if (!isUnreachable(error)) {
          hasRealSessionRef.current = false;
          setCsrfToken(null);
        }
        writeState({ ...SIGNED_OUT, isMocked: isUnreachable(error) });
        return null;
      }
    },
    [retireSessionAsks, syncGate, writeState],
  );

  /**
   * Record that a fresh `GET /session` is owed and make sure exactly one check
   * is queued to answer it. Several asks while one is waiting coalesce into that
   * single check — it will capture all of them in its `targetSeq` when it
   * starts — while an ask raised after a check has already *started* queues
   * another, because a running check was sent before the ask was made.
   *
   * The returned promise is the check's own when this call is what queued it,
   * and resolves to null when the ask coalesced into one already waiting.
   */
  const queueSessionCheck = useCallback((): Promise<AuthUser | null> => {
    recheckRequestedRef.current += 1;
    syncGate();
    if (recheckQueuedRef.current) return Promise.resolve(null);
    recheckQueuedRef.current = true;
    return enqueue(async () => {
      // It is starting now, so a later ask has to queue a check of its own.
      recheckQueuedRef.current = false;
      const targetSeq = recheckRequestedRef.current;
      // Everything asked for so far was already answered locally (a preview, a
      // mocked sign-out): there is nothing left for this check to settle.
      if (targetSeq <= recheckSatisfiedRef.current) return null;
      return runSessionCheck(targetSeq);
    });
  }, [enqueue, runSessionCheck, syncGate]);

  const refreshSession = useCallback(async (): Promise<AuthUser | null> => {
    // Whether this call gets to *be* the check depends on what is already in
    // flight: if a mutation owns the queue, or an answer is already owed, this
    // ask coalesces into the queued re-check and the caller gets "no answer
    // yet" (null) and reads provider state, as it does for a deferred probe.
    const busy = pendingMutationsRef.current > 0 || sessionAnswerOwed();
    const answer = queueSessionCheck();
    return busy ? null : answer;
  }, [queueSessionCheck, sessionAnswerOwed]);

  useEffect(() => {
    void refreshSession();
  }, [refreshSession]);

  // A page restored from the back/forward cache keeps its old React state.
  // Re-ask the server so a session revoked by logout cannot reappear.
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      // Raising the ask closes the derived gate on its own, *before* any check
      // runs: until GET /session confirms the session, the restored protected
      // view is unverified, so RequireSession must hide it instead of trusting
      // the cached render. If an operation owns the queue the ask coalesces
      // into a re-check that runs once the queue drains, and — because the ask
      // is counted, not flagged — a check already in flight cannot answer it.
      void refreshSession();
    };
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, [refreshSession]);

  const login = useCallback(
    (username: string, password: string): Promise<AuthUser> => {
      pendingMutationsRef.current += 1;
      syncGate();
      // A fresh attempt supersedes whatever the previous one had to say. The
      // attempt is numbered so that when it settles it can tell its own stale
      // feedback from a failure raised by an attempt made after it.
      const attempt = (loginAttemptRef.current += 1);
      clearLoginErrorThrough(attempt);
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
        syncGate();

        // A 200 minted a cookie; a failure that cannot prove otherwise may have
        // minted one whose response was lost. Either way a sign-out from here
        // has to go to the server, whatever the preview badge says.
        if (user || !provesNoSessionWasWritten(failure)) hasRealSessionRef.current = true;

        if (user) {
          // Keep the minted token as the in-memory fallback whatever happens
          // next: if the session that stands at the end is this login's, that
          // is the token its writes need, and a dead one only earns a 401.
          setCsrfToken(token);
          // This attempt succeeded, so no failure it or an earlier attempt
          // raised is worth showing any more — including on the reconciliation
          // path, where a sibling's rejection may already have landed. A
          // failure from a *later* attempt is left standing.
          clearLoginErrorThrough(attempt);
          if (otherWorkPending()) {
            // Another mutation is queued behind this one, or a server answer is
            // still owed. This 200 proves a cookie was minted, not that it is
            // the one left standing when the queue drains — "authenticated"
            // here would be a guess, and the session answer may well be a 401.
            // So ask, and let GET /session have the last word; the derived gate
            // keeps protected content hidden in the meantime.
            queueSessionCheck();
          } else {
            writeState({ user, status: "authenticated", isMocked: false, csrfToken: token });
            // A clean 200 with nothing else outstanding *is* a fresh server
            // answer about this cookie, and the sign-out that failed before it
            // is no longer worth reporting.
            setLogoutError(null);
          }
          return user;
        }

        // The caller is owed the rejection, and so is the form — which the gate
        // may unmount before it can show anything.
        recordLoginError(attempt, failure);
        if (!provesNoSessionWasWritten(failure) || otherWorkPending()) {
          // Either the failure cannot prove no cookie was written (a malformed
          // 2xx, a network error, a 5xx), or something else is still queued or
          // owed whose answer outranks this rejection. Reconcile behind the
          // gate rather than claiming a signed-out state the server never gave.
          queueSessionCheck();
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
      clearLoginErrorThrough,
      enqueue,
      holdsConfirmedSession,
      otherWorkPending,
      queueSessionCheck,
      recordLoginError,
      syncGate,
      writeState,
    ],
  );

  const logout = useCallback((): Promise<void> => {
    pendingMutationsRef.current += 1;
    syncGate();
    return enqueue(async () => {
      // The local shortcut is only for a session that never reached a server:
      // VITE_MOCK_AUTH, or a preview entered against an unreachable backend. A
      // real login that answered 200 — even one still behind the loading gate —
      // makes `hasRealSessionRef` true, and then the sign-out must be a real
      // POST /logout, or the server session would outlive the signed-out UI.
      if (MOCK_AUTH_FORCED || (stateRef.current.isMocked && !hasRealSessionRef.current)) {
        pendingMutationsRef.current -= 1;
        // There is no server session to ask about, so nothing can be owed; a
        // queued check will see the asks retired and step aside.
        retireSessionAsks();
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
      syncGate();

      // A confirmed end (or a 401 saying it was already over) is the one thing
      // that clears the server-session obligation. A failure leaves it: the
      // session may well still be live.
      if (!failure) hasRealSessionRef.current = false;

      // The caller is owed an explanation it can still show after the loading
      // gate unmounts the view that asked for the sign-out.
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
      } else {
        // A confirmed end, with nothing else outstanding.
        setCsrfToken(null);
        writeState(SIGNED_OUT);
      }

      if (failure) throw failure;
    });
  }, [
    enqueue,
    otherWorkPending,
    queueSessionCheck,
    retireSessionAsks,
    syncGate,
    writeState,
  ]);

  const loginAsMockedPreview = useCallback(
    (username = "preview"): boolean => {
      // Preview sign-in is only legitimate when the backend is unreachable or
      // VITE_MOCK_AUTH=true; otherwise it would fake a session the guard trusts.
      if (!MOCK_AUTH_FORCED && !stateRef.current.isMocked) return false;
      // Refuse while the gate is closed — a real login or logout is queued or
      // running, or a `GET /session` answer is still owed. Whatever is in there
      // owns the session that stands when the queue drains, and a preview
      // written over the top of it would hide a real obligation (the round-4
      // Critical: a 200 behind the gate followed by a preview, then a sign-out
      // that never reached the server). Once the gate is open again there is
      // nothing in flight to overwrite, so preview is offered as before — and
      // `hasRealSessionRef` still sends any later sign-out to the server.
      if (!MOCK_AUTH_FORCED && (pendingMutationsRef.current > 0 || sessionAnswerOwed())) {
        return false;
      }
      // Nothing server-side is owed to a preview session, and an unreachable
      // backend has no answer to give: retire the asks instead of hanging on them.
      retireSessionAsks();
      setLogoutError(null);
      clearLoginError();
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
      return true;
    },
    [clearLoginError, retireSessionAsks, sessionAnswerOwed, writeState],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      // The rendered status, as opposed to the last answer the server gave:
      // while a mutation is queued or an ask is unanswered, what is on screen
      // may not be trusted, so protected views stay behind the gate. The answer
      // itself is kept in `state`, where a definitive credential rejection can
      // still consult it rather than discarding a confirmed session.
      status: gateClosed ? "loading" : state.status,
      login,
      logout,
      refreshSession,
      loginAsMockedPreview,
      isAuthMutating,
      logoutError,
      clearLogoutError,
      loginError,
      clearLoginError,
    }),
    [
      state,
      gateClosed,
      login,
      logout,
      refreshSession,
      loginAsMockedPreview,
      isAuthMutating,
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

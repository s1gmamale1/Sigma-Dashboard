/**
 * Session context for the Sigma platform SPA.
 *
 * ADR 0003: the session lives in an HttpOnly cookie the browser cannot read, so
 * "am I signed in?" is answered by asking the server (`GET .../auth/session`),
 * never by reading a token out of storage.
 *
 * ## Three states of knowledge, not a boolean
 *
 * What the server has said about the cookie is tracked as
 * `serverSession: "confirmed-present" | "confirmed-absent" | "unknown"`, and it
 * starts **unknown**. That distinction is the whole point: an unreachable probe,
 * a 5xx, a 403 or a malformed body all leave us knowing *nothing*, and a sign-out
 * taken on "we have never heard otherwise" is exactly how a real server session
 * outlives the signed-out UI. Only two answers are evidence of absence — a 401
 * and a valid `{ data: null }` envelope — and only a confirmed `logged_out: true`
 * revokes one.
 *
 * Every sign-out sends `POST /logout`: even confirmed absence can become stale
 * when another tab signs in with the shared cookie. Preview and forced mock
 * mode (`VITE_MOCK_AUTH=true`) are presentation settings, never permission to
 * suppress server revocation.
 *
 * ## One serialized queue, not a pile of flags
 *
 * Earlier revisions tried to referee overlapping auth calls with generation
 * counters and epochs, and every round a new overlap permutation slipped
 * through. So they are gone. `login()`, `logout()` and every session check —
 * the mount probe, a bfcache revalidation, a reconciliation a mutation is owed
 * — are appended to **one promise chain**, so at most one auth operation is in
 * flight at a time. Logout aborts an active session read before taking its turn;
 * session reads also have a deadline covering headers and body consumption.
 * Cancelled reads cannot publish late answers, and queued reads yield to logout
 * while keeping their revalidation asks outstanding until after revocation.
 *
 * Two refs carry the rest of the protocol:
 *
 * - `pendingMutationsRef` — logins and logouts that have been requested but not
 *   settled (queued *or* running). A mutation that settles while this is still
 *   above zero cannot vouch for the state it would write, because another
 *   mutation is about to change it.
 * - `recheckRequestedRef` / `recheckSatisfiedRef` — a monotonic pair, not a
 *   boolean. `requested` counts the asks for a fresh `GET /session` answer: the
 *   mount reserves request 1, a bfcache restore makes one, and so does a
 *   mutation that ended without being able to vouch for the session cookie. A
 *   check captures `requested` as its own `targetSeq` when it **starts**, and
 *   raises `satisfied` to that target when it **settles** — so an ask raised
 *   while a check is already running stays outstanding and forces a fresh GET,
 *   instead of being swallowed by the answer to the question that preceded it.
 *   *Only* a settled GET advances `satisfied`: neither preview, nor forced mode,
 *   nor a successful mutation may consume a persisted-pageshow request.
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
 * ask has been answered. Once the gate opens, settled-but-unknown knowledge
 * renders as `"unavailable"`: a recovery screen, never "you are signed out".
 *
 * ## Feedback lives here, above both gates
 *
 * A failed sign-in or sign-out is recorded in the provider and rendered by one
 * shared `AuthFeedbackBanner` mounted inside this provider, above the router.
 * The reconciliation a failure triggers can land on *either* screen — a failed
 * sign-out whose session is still live comes back to the shell, a failed
 * sign-in that turns out to have minted a cookie lands on the shell too — and a
 * message rendered by one screen is lost the moment the gate unmounts it.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";

import { QueryClientContext } from "@tanstack/react-query";
import { flushSync } from "react-dom";

import { ApiError, apiFetch, getCsrfToken, readCsrfCookie, setCsrfToken } from "./api";
import {
  LOGIN_RECOVERED_MESSAGE,
  LOGOUT_FAILED_MESSAGE,
  PASSWORD_CHANGE_UNVERIFIED_MESSAGES,
  SESSION_TIMED_OUT_MESSAGE,
  SESSION_UNVERIFIED_MESSAGE,
  messageForError,
} from "./authMessages";
import { parseAreas } from "./areas";
import { READ_NAMESPACES } from "./readNamespaces";
export { canReadArea, canWriteArea, getUserAreas } from "./areas";
import type { AreaMap, AuthState, AuthUser, ServerSessionKnowledge } from "./types";

/** Bound the complete session read (headers plus JSON), not just fetch(). */
const SESSION_TIMEOUT_MS = 10_000;
/**
 * Bound the complete change-password POST (headers plus JSON) the same way. A
 * hung request otherwise leaves the one screen a temp-password account can act
 * on stuck on "Changing password…" with nothing to do (QA `sigma-w4-gate`
 * Minor). Longer than the session read's deadline: this request hashes a
 * password and revokes every session for the account before it answers.
 */
const CHANGE_PASSWORD_TIMEOUT_MS = 15_000;

const AUTH_BASE = "/api/v1/platform/auth";
/** The server's own three roles (backend/app/permissions.py). There is no `lead`. */
const ROLES: ReadonlyArray<AuthUser["role"]> = ["admin", "manager", "viewer"];
/** Gateway statuses that mean "the API is not answering", not "you are signed out". */
const GATEWAY_STATUSES = new Set([502, 503, 504]);

/**
 * MOCKED preview is a *development* affordance and nothing else. A production
 * build may neither offer it nor enter it — not on an outage, and not with
 * `VITE_MOCK_AUTH=true`, which is a build setting anyone can set and which must
 * never be able to put a fake viewer in front of real operators. What a
 * production outage gets instead is the settled-but-unknown recovery screen,
 * which is honest and retryable.
 *
 * `import.meta.env.DEV` is a real boolean in a Vite build; a stubbed env may
 * hand it over as a string, so both are accepted and everything else is
 * production.
 */
function isDevBuild(): boolean {
  const dev: unknown = import.meta.env.DEV;
  return dev === true || dev === "true";
}

/** Whether preview may be offered or entered at all in this build. */
function previewAvailable(): boolean {
  return isDevBuild();
}

/**
 * Read at each decision point rather than once at import: the flag decides
 * preview *eligibility* only, and nothing about it is allowed to be baked in
 * ahead of the answers the server gives.
 */
function mockAuthForced(): boolean {
  return previewAvailable() && import.meta.env.VITE_MOCK_AUTH === "true";
}

export { LOGOUT_FAILED_MESSAGE } from "./authMessages";

/** The id that the sign-in fields point their `aria-describedby` at. */
export const AUTH_SIGNIN_MESSAGE_ID = "auth-feedback-signin-message";

/** One provider-owned sign-in feedback record. A recovered notice is not an error. */
interface LoginFeedback {
  id: number;
  kind: "failure" | "recovered";
  error?: unknown;
}

interface LogoutFeedback {
  id: number;
  message: string;
}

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
   * Preview-only sign-in, offered when the backend is unreachable or when
   * preview is configured for the build. Always MOCKED, and refused —
   * returning false — while the loading gate is closed: whatever is in the
   * queue owns the session that stands when it drains, and a preview written
   * over the top of it would hide a real obligation.
   */
  loginAsMockedPreview(username?: string): boolean;
  /**
   * A real login or logout is queued or running. The preview shortcut is
   * disabled while this is true, so it cannot be offered as a way around an
   * authentication attempt that may already have minted a cookie.
   */
  isAuthMutating: boolean;
  /**
   * *Why* preview is on offer, so the screen can say so honestly:
   *
   * - `"unreachable"` — the API did not answer at all (network failure, or a
   *   gateway status that never reached the app).
   * - `"timeout"` — the session read hit this app's own deadline and we
   *   aborted it. The server never got to answer, so it is not an outage.
   * - `"configured"` — `VITE_MOCK_AUTH=true` configures preview for this build;
   *   the server may well have answered, including with a 403.
   * - `"unverified"` — neither: a preview session is standing over a session
   *   this browser could not verify.
   *
   * Session *knowledge* cannot answer this on its own — it is equally "unknown"
   * after a 403 the server definitely did answer — so the copy may not be
   * derived from it.
   */
  previewReason: "unreachable" | "timeout" | "configured" | "unverified";
  /** Message from the last failed logout, retained across the loading gate. */
  logoutError: string | null;
  /** Dismiss that message; a successful logout or login clears it too. */
  clearLogoutError(): void;
  /**
   * The error the last failed sign-in rejected with, retained across the
   * loading gate because a reconciliation unmounts the form that asked. The
   * raw error is kept rather than copy, so the mapper owns the wording. A
   * *recovered* sign-in notice is not a `loginError`.
   */
  loginError: unknown;
  /** Dismiss that failure; the next attempt and a success clear it too. */
  clearLoginError(): void;
  /**
   * This visitor owes the server a new password: either the session payload says
   * `must_change_password`, or a W3 read came back 403 with
   * `X-Sigma-Auth-State: password-change-required`. Never true for a preview
   * (MOCKED) viewer, which authenticates nobody and owes nothing.
   *
   * While it is true the app shell may not be rendered at all — not one W3 read
   * may be asked for — so the router sends the visitor to /change-password.
   */
  passwordChangeRequired: boolean;
  /**
   * Record that obligation from a refusal the server answered, without asking
   * `GET /session` again: the header is the answer, and a recheck here would
   * close the gate, remount the page and re-ask the read that was refused.
   * Idempotent, so repeated refusals cannot cycle.
   */
  requirePasswordChange(): void;
  /**
   * `POST /auth/change-password`. On success the backend revokes *every*
   * session for the account and clears the cookies, so this clears the query
   * cache and the local session state too and leaves the visitor signed out
   * with `passwordChangedNotice` raised. Rejects with the `ApiError` so the
   * screen can show what the server said about the input.
   */
  changePassword(currentPassword: string, newPassword: string): Promise<void>;
  /** A change completed: the sign-in screen tells them to sign in again. */
  passwordChangedNotice: boolean;
  /**
   * A change whose outcome could not be confirmed, reconciled against
   * `GET /session` and explained in the visitor's own terms. Held by the
   * provider because the reconciliation's gate unmounts the form that asked, so
   * the message has to survive onto whichever screen the answer leads to — the
   * form itself if the session is still standing, sign-in if it is gone.
   */
  passwordChangeMessage: string | null;
  /** Dismiss that explanation; a new attempt and a sign-in clear it too. */
  clearPasswordChangeMessage(): void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/* -------------------------------------------------------------------------- */
/* Payload mapping                                                             */
/* -------------------------------------------------------------------------- */

interface SessionPayload {
  id?: string;
  /**
   * Typed as `unknown` on purpose: this comes straight off the wire, and the
   * locked state table makes a nonempty *string* part of what "a valid user"
   * means. Declaring it `string` would let `123` or `true` through unchecked.
   */
  username?: unknown;
  display_name?: string;
  displayName?: string;
  role?: string;
  permissions?: Record<string, unknown>;
  areas?: unknown;
  must_change_password?: boolean;
  csrf_token?: string;
  /** Defensive: some deployments nest the user under `data.user`. */
  user?: SessionPayload;
}

/** Flat `data` is the contract; `data.user` is tolerated defensively. */
function unwrapPayload(payload: SessionPayload | null): SessionPayload | null {
  if (!payload) return null;
  if (payload.user && typeof payload.user === "object") {
    const nested = { ...payload.user, csrf_token: payload.user.csrf_token ?? payload.csrf_token };
    if (!Object.prototype.hasOwnProperty.call(payload.user, "areas") &&
      Object.prototype.hasOwnProperty.call(payload, "areas")) {
      nested.areas = payload.areas;
    }
    return nested;
  }
  return payload;
}

function toRole(role: string | undefined): AuthUser["role"] {
  return ROLES.find((candidate) => candidate === role) ?? "viewer";
}

/**
 * The locked state table's "valid session/login user": a **nonempty string**
 * `username`. Truthiness is not enough — `123`, `true`, `[]` and `{}` are all
 * truthy, and `"   "` names nobody — and a payload that fails this is
 * *malformed*, not proof that no session exists: the callers reconcile it
 * against `GET /session` rather than signing anybody in or out.
 */
function validUsername(value: unknown): string | null {
  if (typeof value !== "string") return null;
  return value.trim().length > 0 ? value : null;
}

function mapUser(payload: SessionPayload | null): AuthUser | null {
  const source = unwrapPayload(payload);
  if (!source) return null;
  // Applies to the tolerated nested `data.user` too: `unwrapPayload` has
  // already hoisted it, so there is one place this rule has to hold.
  const username = validUsername(source.username);
  if (username === null) return null;
  // The server is the only authority on what this session may read, so a live
  // payload has to carry its complete five-area map (backend `areas_for_role`).
  // A missing or malformed one is a *malformed* payload — the same class as a
  // bad username, reconciled against `GET /session` — and never a licence for
  // the frontend to infer grants from the role.
  let areas: AreaMap;
  try { areas = parseAreas(source.areas); } catch { return null; }
  return {
    areas,
    // The contract carries no separate id; the username is the stable handle.
    id: source.id ?? username,
    username,
    displayName: source.display_name ?? source.displayName ?? username,
    role: toRole(source.role),
    mustChangePassword: Boolean(source.must_change_password),
    isMocked: false,
  };
}

/**
 * Statuses on which the server answered the *credentials* themselves, so no
 * session cookie can have been written by this attempt. Everything else a login
 * can fail with — a 5xx, a network error, a 2xx whose body is not a session —
 * may have minted a cookie whose response was lost, and must be settled by
 * asking the server. None of these prove an *older* session is absent.
 */
const CREDENTIAL_REJECTIONS = new Set([401, 403, 422, 429]);

function provesNoSessionWasWritten(error: unknown): boolean {
  return error instanceof ApiError && CREDENTIAL_REJECTIONS.has(error.status);
}

/**
 * Did the server answer `POST /change-password` *about the request itself*, so
 * the password certainly did not change? A 4xx other than 401 (handled on its
 * own, as the session's business) and 408 (a timeout, which is nobody's answer)
 * is the backend refusing what was sent: a wrong current password, a rejected
 * new one, a rate limit, a route that is not there.
 *
 * Everything else — a dead socket, a gateway, a 5xx, a 2xx that never said
 * `password_changed: true` — may well have changed the password and revoked
 * every session for the account before its answer was lost, so it proves
 * nothing and has to be reconciled against `GET /session`.
 */
function changePasswordWasRefused(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  return error.status >= 400 && error.status < 500 && error.status !== 401 && error.status !== 408;
}

/**
 * Did the API fail to *answer*, as opposed to answering something unwelcome? A
 * 403 is an answer; a dead socket and a gateway that never reached the app are
 * not. Only this may be described to the visitor as "not reachable".
 */
function apiWasUnreachable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  return error.status === 0 || GATEWAY_STATUSES.has(error.status);
}

/** Knowledge, viewer and preview eligibility — everything the render derives from. */
interface Knowledge {
  user: AuthUser | null;
  serverSession: ServerSessionKnowledge;
  /** Preview eligibility after the latest session result. Never evidence of absence. */
  previewOffered: boolean;
  /**
   * Whether the latest auth response was a transport failure rather than an
   * answer. Preview copy is selected from this and the build configuration —
   * *not* from `serverSession`, which is equally "unknown" after a 403 the
   * server very much did answer.
   */
  apiUnreachable: boolean;
  /**
   * The latest session read hit *our* deadline and we aborted it. That is a
   * client timeout, not a verdict on the server: QA's §3 run had a healthy API
   * serving every other route while one `GET /session` was held open, so
   * "the API is not reachable" was a false claim. Recorded separately so the
   * copy can say what actually happened.
   */
  sessionTimedOut: boolean;
}

/** Keeps the queue chain alive regardless of how an operation finished. */
const IGNORE = () => undefined;

/* -------------------------------------------------------------------------- */
/* Shared feedback banner                                                      */
/* -------------------------------------------------------------------------- */

const bannerStyles: Record<string, CSSProperties> = {
  region: { display: "grid", gap: "var(--sp-2, 8px)" },
  row: {
    display: "flex",
    flexWrap: "wrap",
    gap: "var(--sp-3, 12px)",
    alignItems: "center",
    justifyContent: "space-between",
    padding: "var(--sp-3, 12px) var(--sp-4, 16px)",
    borderRadius: "var(--r-action)",
    border: "1px solid var(--error)",
    background: "var(--error-bg)",
    color: "var(--error)",
    fontSize: "var(--fs-support, 13px)",
  },
  notice: {
    display: "flex",
    flexWrap: "wrap",
    gap: "var(--sp-3, 12px)",
    alignItems: "center",
    justifyContent: "space-between",
    padding: "var(--sp-3, 12px) var(--sp-4, 16px)",
    borderRadius: "var(--r-action)",
    border: "1px solid var(--attention)",
    background: "var(--attention-bg)",
    color: "var(--attention)",
    fontSize: "var(--fs-support, 13px)",
  },
  /**
   * The same notice with nothing in it yet. The region is mounted in every
   * state, because an `aria-live` node has to *exist* before its text changes
   * for the change to be announced — a `role="status"` inserted already
   * carrying its message is the shape most screen readers stay quiet about.
   * (`components/w3/primitives.tsx` keeps one host for the same reason.)
   *
   * Out of flow when empty, so it costs nothing: an absolutely positioned child
   * of a grid is not a grid item, so the container's `gap` keeps no track for
   * it, and with both offsets auto it stays at its static position. Unlike
   * `display: none` or `visibility: hidden`, it stays in the accessibility tree
   * — which is the whole point of mounting it early.
   */
  noticeEmpty: { position: "absolute", padding: 0, border: "none" },
  action: { flex: "none" },
};

/**
 * The one copy of the auth feedback, mounted inside the provider and above the
 * router so it survives every gate, remount and redirect. Each record carries
 * its own dismissal, and the two are ordered by operation id so the newer
 * message reads first.
 */
function AuthFeedbackBanner({
  login,
  logout,
  unverified,
  timedOut,
  onCheckSession,
  onDismissLogin,
  onDismissLogout,
}: {
  login: LoginFeedback | null;
  logout: LogoutFeedback | null;
  /** Settled, with no answer about the cookie either way. */
  unverified: boolean;
  /** That state was reached by this app's own deadline, not by the server. */
  timedOut: boolean;
  onCheckSession: () => void;
  onDismissLogin: () => void;
  onDismissLogout: () => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const loginDismissRef = useRef<HTMLButtonElement>(null);
  const logoutDismissRef = useRef<HTMLButtonElement>(null);
  /** Bumped by a dismissal, so focus can be moved off the control that went away. */
  const [dismissals, setDismissals] = useState(0);

  useEffect(() => {
    if (dismissals === 0) return;
    const next =
      loginDismissRef.current ?? logoutDismissRef.current ?? containerRef.current;
    next?.focus();
  }, [dismissals]);

  const loginAlert = login ? (
    <div className="status" role="alert" style={bannerStyles.row} key="signin">
      {/* The id sits on the message, not the row, so the fields'
          aria-describedby does not read the Dismiss button aloud. */}
      <span id={AUTH_SIGNIN_MESSAGE_ID}>
        {login.kind === "recovered" ? LOGIN_RECOVERED_MESSAGE : messageForError(login.error)}
      </span>
      <button
        type="button"
        ref={loginDismissRef}
        className="action action--quiet action--small"
        style={bannerStyles.action}
        onClick={() => {
          onDismissLogin();
          setDismissals((count) => count + 1);
        }}
      >
        Dismiss sign-in message
      </button>
    </div>
  ) : null;

  const logoutAlert = logout ? (
    <div className="status status--error" role="alert" style={bannerStyles.row} key="signout">
      <span>{logout.message}</span>
      <button
        type="button"
        ref={logoutDismissRef}
        className="action action--quiet action--small"
        style={bannerStyles.action}
        onClick={() => {
          onDismissLogout();
          setDismissals((count) => count + 1);
        }}
      >
        Dismiss sign-out message
      </button>
    </div>
  ) : null;

  // Ordered by operation id: the later operation's message reads first.
  const alerts =
    login && logout && logout.id > login.id
      ? [logoutAlert, loginAlert]
      : [loginAlert, logoutAlert];

  // The container is persistent — dismissing the last message has to leave
  // focus somewhere — so it only takes up room when it has something to say.
  const hasContent = Boolean(login || logout || unverified);

  return (
    <div
      className="auth-feedback"
      data-testid="auth-feedback"
      ref={containerRef}
      tabIndex={-1}
      style={{
        ...bannerStyles.region,
        padding: hasContent ? "var(--sp-3, 12px) var(--sp-4, 16px) 0" : 0,
      }}
    >
      {alerts}
      {/* A live region, so a visitor who is not watching this corner still
          hears that the session could not be verified — and that there is a
          retry here. `status` rather than `alert`: it is a state of affairs
          with something to do about it, not an error, so it is announced
          politely, after whatever the screen reader is already saying. Matches
          the sign-in screen's own notices.

          Mounted in every state, with only its *contents* conditional: the
          region has to be on the page before the text arrives in it, or the
          insertion is not a change to a live region at all (QA sigma-w5-gate
          M-28). Empty, it is taken out of flow and carries no box. */}
      <div role="status" style={unverified ? bannerStyles.notice : bannerStyles.noticeEmpty}>
        {unverified ? (
          <>
            <span>{timedOut ? SESSION_TIMED_OUT_MESSAGE : SESSION_UNVERIFIED_MESSAGE}</span>
            <button
              type="button"
              className="action action--quiet action--small"
              style={bannerStyles.action}
              onClick={onCheckSession}
            >
              Check session
            </button>
          </>
        ) : null}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Provider                                                                    */
/* -------------------------------------------------------------------------- */

export function AuthProvider({ children }: { children: ReactNode }) {
  // Optional for standalone auth consumers; the app supplies this above both gates.
  const queryClient = useContext(QueryClientContext);
  /**
   * Tail of the serialized auth queue. Every login, logout and session check is
   * appended to it, so exactly one of them runs at a time and a later call
   * starts only once the current one has settled.
   */
  const queueRef = useRef<Promise<unknown>>(Promise.resolve());
  /** A read must never prevent a requested server revocation. */
  const sessionControllerRef = useRef<AbortController | null>(null);
  /**
   * The change-password POST in flight, so its own deadline — and a sign-out —
   * can stop waiting for it. A password change may not prevent a requested
   * revocation either: the queue is serialized, so a sign-out can only take its
   * turn once this POST has given up.
   */
  const changePasswordControllerRef = useRef<AbortController | null>(null);
  /**
   * Sign-outs *requested* over this provider's lifetime, monotonic. A password
   * change that settles after one of these started may not publish anything:
   * the visitor asked to leave, and the sign-out owns the state from then on.
   */
  const signOutRequestsRef = useRef(0);
  /** Logins and logouts requested but not yet settled (queued *or* running). */
  const pendingMutationsRef = useRef(0);
  /** Reads queued before a sign-out must yield to server revocation too. */
  const pendingLogoutsRef = useRef(0);
  /** Asks for a fresh `GET /session`. The mount reserves request 1. */
  const recheckRequestedRef = useRef(1);
  /** How far those asks have been answered by a check that actually settled. */
  const recheckSatisfiedRef = useRef(0);
  /** A check sits in the queue and has not started yet, so asks coalesce. */
  const recheckQueuedRef = useRef(false);
  /** The mount check is reserved once per provider lifetime, effect replay or not. */
  const mountCheckStartedRef = useRef(false);
  /**
   * Is this tab at the front? Usually yes: a mount happens in the tab the
   * visitor is looking at, and it has just asked the server. But a tab the
   * browser restored into the background, or one opened behind the page in
   * front, mounts **hidden** — and nobody has yet looked at what it rendered.
   * Starting such a tab at the front makes its first activation find nothing to
   * do, leaving an authenticated shell on screen over a session no one checked
   * since the load. A ref rather than an effect-local, so an effect replay
   * cannot forget either fact.
   */
  const atFrontRef = useRef(typeof document === "undefined" || document.visibilityState !== "hidden");
  /** Numbers each login/logout, so feedback can tell older from newer. */
  const mutationSeqRef = useRef(0);
  /** An uncertain login awaiting the session check that may vindicate it. */
  const loginRecoveryRef = useRef<{ id: number } | null>(null);
  /**
   * A preview sign-out the server answered 401 ("Missing bearer token"), whose
   * feedback is waiting on `GET /session`. The POST always goes out — a preview
   * may be standing over a real cookie — and with no cookie at all the backend
   * answers 401, which is the server saying there was nothing to end rather
   * than a sign-out that failed. Only a confirmed absence settles it that way.
   */
  const previewSignOutRef = useRef<{ id: number } | null>(null);
  /**
   * A password change whose outcome nobody can vouch for — a network failure, a
   * 5xx, a 2xx that never confirmed — waiting on the `GET /session` that says
   * whether the account's sessions were revoked (which is what a completed
   * change does). No second POST is ever sent: the only thing asked again is
   * the session.
   */
  const passwordChangeRecoveryRef = useRef<{ id: number } | null>(null);
  /** Watermarks that keep dismissed/superseded operations from publishing again. */
  const loginSuppressedRef = useRef(0);
  const logoutSuppressedRef = useRef(0);

  const [knowledge, setKnowledge] = useState<Knowledge>(() => ({
    user: null,
    serverSession: "unknown",
    previewOffered: mockAuthForced(),
    apiUnreachable: false,
    sessionTimedOut: false,
  }));
  /**
   * Knowledge as the queue last wrote it. Operations run long after the render
   * that started them, so they read decisions off this rather than a closure.
   */
  const knowledgeRef = useRef<Knowledge>(knowledge);
  /** The derived gate, mirrored into React state so a change re-renders. */
  const [gateClosed, setGateClosed] = useState(true);
  /** Just the mutation half of it, for screens that stay above the gate. */
  const [isAuthMutating, setIsAuthMutating] = useState(false);
  const [loginFeedback, setLoginFeedback] = useState<LoginFeedback | null>(null);
  const [logoutFeedback, setLogoutFeedback] = useState<LogoutFeedback | null>(null);
  /**
   * A password-change obligation learned from a *refusal* rather than from the
   * session payload — the 403 carrying `X-Sigma-Auth-State`. Kept beside the
   * payload's own `mustChangePassword` instead of written into the user, so the
   * next answer the server gives still owns what the session is.
   */
  const [refusedForPasswordChange, setRefusedForPasswordChange] = useState(false);
  const [passwordChangedNotice, setPasswordChangedNotice] = useState(false);
  /**
   * Copy for an *unverified* change, held here rather than on the screen that
   * asked: the reconciliation closes the gate, and the gate unmounts the
   * change-password form. The same message then reaches whichever screen the
   * answer sends the visitor to — the form again, or sign-in.
   */
  const [passwordChangeMessage, setPasswordChangeMessage] = useState<string | null>(null);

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

  /** The single writer, so `knowledgeRef` cannot drift from what React renders. */
  const writeKnowledge = useCallback(
    (next: Knowledge | ((previous: Knowledge) => Knowledge)) => {
      const resolved = typeof next === "function" ? next(knowledgeRef.current) : next;
      if (resolved.serverSession === "confirmed-absent" && resolved.user === null) {
        // Clear before publishing signed-out state, even when logout rejected or
        // a session revalidation discovered expiry while the shell was unmounted.
        queryClient?.clear();
      }
      if (resolved.user && !resolved.user.isMocked) {
        if (resolved.user.mustChangePassword) {
          // Clear *before* publishing this user. An older tab restored from the
          // back/forward cache still holds the records it read before the reset,
          // and inside the client's staleTime window nothing re-asks the server
          // for them — so the 403 the backend would now give is never seen and
          // the stale records render again (QA evidence §1a/§1b). Dropping them
          // here is what makes the obligation enforceable in the UI at once.
          queryClient?.clear();
        } else {
          // The server says this account owes nothing, which retires a refusal
          // recorded from a 403 header: the change went through.
          setRefusedForPasswordChange(false);
        }
      }
      knowledgeRef.current = resolved;
      setKnowledge(resolved);
    },
    [queryClient],
  );

  /**
   * An outcome that says nothing about the cookie. A preview viewer is kept —
   * it was never a claim about the server — and a real user is dropped rather
   * than left standing on evidence we no longer have. The transport CSRF
   * fallback is preserved, so revocation remains possible.
   */
  const applyUncertain = useCallback(
    (
      previewOffered?: boolean,
      apiUnreachable = false,
      /**
       * `sessionTimedOut` — our own deadline fired, so the copy may say so.
       * `dropPreview` — the visitor asked to leave preview (a preview sign-out
       * the server answered 401, i.e. "there was no session to end"), so the
       * MOCKED viewer goes even though nothing about the cookie is known.
       */
      extra: { sessionTimedOut?: boolean; dropPreview?: boolean } = {},
    ) => {
      writeKnowledge((previous) => ({
        user: previous.user?.isMocked && !extra.dropPreview ? previous.user : null,
        serverSession: "unknown",
        previewOffered: previewOffered ?? previous.previewOffered,
        apiUnreachable,
        sessionTimedOut: extra.sessionTimedOut === true,
      }));
    },
    [writeKnowledge],
  );

  /** The server said there is no session: the memory token is dead too. */
  const applyConfirmedAbsence = useCallback(
    (previewOffered: boolean) => {
      setCsrfToken(null);
      writeKnowledge({
        user: null,
        serverSession: "confirmed-absent",
        previewOffered,
        // It answered, so whatever preview is offered here is configured.
        apiUnreachable: false,
        sessionTimedOut: false,
      });
    },
    [writeKnowledge],
  );

  /* ---------------------------------------------------------------------- */
  /* Feedback bookkeeping                                                    */
  /* ---------------------------------------------------------------------- */

  /**
   * Retract sign-in feedback that operation `id` supersedes, and stop every
   * operation up to `id` from publishing afterwards. Feedback belonging to a
   * genuinely *later* operation outranks this one and is left alone.
   */
  const clearLoginFeedbackThrough = useCallback((id: number) => {
    loginSuppressedRef.current = Math.max(loginSuppressedRef.current, id);
    setLoginFeedback((current) => (current && current.id > id ? current : null));
  }, []);

  const clearLogoutFeedbackThrough = useCallback((id: number) => {
    logoutSuppressedRef.current = Math.max(logoutSuppressedRef.current, id);
    setLogoutFeedback((current) => (current && current.id > id ? current : null));
  }, []);

  const recordLoginFeedback = useCallback(
    (id: number, kind: LoginFeedback["kind"], error?: unknown) => {
      if (id <= loginSuppressedRef.current) return;
      setLoginFeedback((current) => (current && current.id > id ? current : { id, kind, error }));
    },
    [],
  );

  const recordLogoutFailure = useCallback((id: number) => {
    if (id <= logoutSuppressedRef.current) return;
    setLogoutFeedback((current) =>
      current && current.id > id ? current : { id, message: LOGOUT_FAILED_MESSAGE },
    );
  }, []);

  /**
   * Replace a still-visible failure *in place* with the recovered notice. A
   * dismissed or superseded one is not recreated, and the caller's promise
   * stays rejected: the check proved a session exists, not that these
   * credentials made it.
   */
  const markLoginRecovered = useCallback((id: number) => {
    setLoginFeedback((current) =>
      current && current.id === id && current.kind === "failure" ? { id, kind: "recovered" } : current,
    );
  }, []);

  const clearLogoutError = useCallback(() => {
    // An explicit dismissal covers every operation raised so far, so one still
    // settling may not bring its own failure back afterwards.
    logoutSuppressedRef.current = Math.max(logoutSuppressedRef.current, mutationSeqRef.current);
    setLogoutFeedback(null);
  }, []);

  const clearLoginError = useCallback(() => {
    loginSuppressedRef.current = Math.max(loginSuppressedRef.current, mutationSeqRef.current);
    setLoginFeedback(null);
  }, []);

  /* ---------------------------------------------------------------------- */
  /* Queue                                                                   */
  /* ---------------------------------------------------------------------- */

  /**
   * Is anything *else* still outstanding? Each mutation decrements its own
   * entry before asking, so what is left is a sibling that is queued or running
   * plus any session answer still owed.
   */
  const otherWorkPending = useCallback(
    () => pendingMutationsRef.current > 0 || sessionAnswerOwed(),
    [sessionAnswerOwed],
  );

  /** The derived gate, read synchronously off the refs. */
  const gateIsClosed = useCallback(
    () => pendingMutationsRef.current > 0 || sessionAnswerOwed(),
    [sessionAnswerOwed],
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
      const forced = mockAuthForced();
      /** The uncertain login, if any, whose fate this check decides. */
      const recovery = loginRecoveryRef.current;
      /** The preview sign-out, if any, whose 401 this check is reconciling. */
      const previewSignOut = previewSignOutRef.current;
      /**
       * Settle that sign-out's feedback from the answer, not from the 401: only
       * a confirmed absence means there really was nothing to revoke. Anything
       * else — a live session, a 5xx, a dead socket, our own deadline — leaves
       * the sign-out unconfirmed, and the visitor is owed that.
       */
      const settlePreviewSignOut = (confirmedAbsent: boolean) => {
        if (!previewSignOut) return;
        if (confirmedAbsent) clearLogoutFeedbackThrough(previewSignOut.id);
        else recordLogoutFailure(previewSignOut.id);
      };
      /** The unverified password change, if any, this check is reconciling. */
      const passwordRecovery = passwordChangeRecoveryRef.current;
      /**
       * Tell the visitor what the session answer means for their change. A
       * standing session is the sign it did not go through (the backend revokes
       * every session for the account when it does); an absent one is the sign
       * it may well have; no answer at all leaves both open, and says so.
       */
      const settlePasswordChange = (outcome: "present" | "absent" | "unknown") => {
        if (!passwordRecovery) return;
        setPasswordChangeMessage(
          outcome === "present"
            ? PASSWORD_CHANGE_UNVERIFIED_MESSAGES.sessionActive
            : outcome === "absent"
              ? PASSWORD_CHANGE_UNVERIFIED_MESSAGES.signedOut
              : PASSWORD_CHANGE_UNVERIFIED_MESSAGES.unknown,
        );
      };
      const controller = new AbortController();
      sessionControllerRef.current = controller;
      /** Our deadline fired, as opposed to a logout cancelling this read. */
      let timedOut = false;
      const deadline = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, SESSION_TIMEOUT_MS);

      try {
        const { data } = await apiFetch<SessionPayload | null>(`${AUTH_BASE}/session`, {
          signal: controller.signal,
        });
        // A response already queued as a microtask may race the abort request.
        controller.signal.throwIfAborted();
        const user = mapUser(data);
        if (user) {
          writeKnowledge({
            user,
            serverSession: "confirmed-present",
            previewOffered: forced,
            apiUnreachable: false,
            sessionTimedOut: false,
          });
          if (recovery) {
            // A real session is standing. The sign-out that failed before this
            // login is no longer the current story, and the login's own failure
            // becomes an explanation rather than an error.
            clearLogoutFeedbackThrough(recovery.id);
            markLoginRecovered(recovery.id);
          }
          // A session is standing, so a preview sign-out that 401'd did not
          // end it: that failure is real and the visitor has to hear about it.
          settlePreviewSignOut(false);
          settlePasswordChange("present");
          return user;
        }
        if (data === null) {
          // An explicit `{ data: null }` envelope is the server saying "no one".
          applyConfirmedAbsence(forced);
          settlePreviewSignOut(true);
          settlePasswordChange("absent");
          return null;
        }
        // A 2xx carrying something that is not a user proves nothing either way.
        applyUncertain(forced);
        settlePreviewSignOut(false);
        settlePasswordChange("unknown");
        return null;
      } catch (error) {
        const status = error instanceof ApiError ? error.status : -1;
        settlePreviewSignOut(status === 401);
        settlePasswordChange(status === 401 ? "absent" : "unknown");
        if (status === 401) {
          // The backend answered: this is a *real* signed-out state.
          applyConfirmedAbsence(forced);
        } else if (timedOut) {
          // Our own deadline, not the server's silence. The request was aborted
          // before anything could answer, so the API's reachability is unknown
          // and may not be reported as an outage (QA §3 / Observation D).
          applyUncertain(previewAvailable(), false, { sessionTimedOut: true });
        } else if (status === 0 || !(error instanceof ApiError)) {
          // Nothing answered at all, so preview — where a build has it — is
          // honest about the outage. A production build has none, and the
          // settled-but-unknown recovery screen carries the retry instead.
          applyUncertain(previewAvailable(), true);
        } else if (status >= 500) {
          // A gateway status is "nothing reached the app"; a 500 is the app
          // itself answering badly, which is not an unreachable API.
          const gateway = GATEWAY_STATUSES.has(status);
          applyUncertain(forced || (gateway && previewAvailable()), gateway);
        } else {
          // 403, 422, 429 and anything else: not proof of absence — and not
          // proof of an outage either. The server answered.
          applyUncertain(forced);
        }
        return null;
      } finally {
        clearTimeout(deadline);
        sessionControllerRef.current = null;
        // A completed check may retire its ask even if the answer was unknown.
        // Cancellation for logout is the exception handled below.
        if (recovery && loginRecoveryRef.current?.id === recovery.id) {
          loginRecoveryRef.current = null;
        }
        if (previewSignOut && previewSignOutRef.current?.id === previewSignOut.id) {
          previewSignOutRef.current = null;
        }
        if (passwordRecovery && passwordChangeRecoveryRef.current?.id === passwordRecovery.id) {
          passwordChangeRecoveryRef.current = null;
        }
        // A logout-cancelled read did not answer its revalidation ask. Leave it
        // owed so the queue gets a fresh answer after the mutation completes.
        if (!controller.signal.aborted || pendingLogoutsRef.current === 0) {
          recheckSatisfiedRef.current = Math.max(recheckSatisfiedRef.current, targetSeq);
        }
        syncGate();
      }
    },
    [
      applyConfirmedAbsence,
      applyUncertain,
      clearLogoutFeedbackThrough,
      markLoginRecovered,
      recordLogoutFailure,
      syncGate,
      writeKnowledge,
    ],
  );

  /** Put one check in the queue; it captures the latest ask when it starts. */
  const enqueueSessionCheck = useCallback((): Promise<AuthUser | null> => {
    recheckQueuedRef.current = true;
    return enqueue(async () => {
      // It is starting now, so a later ask has to queue a check of its own.
      recheckQueuedRef.current = false;
      // Leave the ask outstanding; logout will queue its replacement. Sending
      // this read now could put another hung GET in front of the revocation.
      if (pendingLogoutsRef.current > 0) return null;
      return runSessionCheck(recheckRequestedRef.current);
    });
  }, [enqueue, runSessionCheck]);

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
  const askForSessionCheck = useCallback((): Promise<AuthUser | null> => {
    recheckRequestedRef.current += 1;
    syncGate();
    if (recheckQueuedRef.current) return Promise.resolve(null);
    return enqueueSessionCheck();
  }, [enqueueSessionCheck, syncGate]);

  const refreshSession = useCallback(async (): Promise<AuthUser | null> => {
    // Whether this call gets to *be* the check depends on what is already in
    // flight: if a mutation owns the queue, or an answer is already owed, this
    // ask coalesces into the queued re-check and the caller gets "no answer
    // yet" (null) and reads provider state, as it does for a deferred probe.
    const busy = gateIsClosed();
    const answer = askForSessionCheck();
    return busy ? null : answer;
  }, [askForSessionCheck, gateIsClosed]);

  // The mount check is request 1, reserved before the first render: the gate
  // starts closed and nothing is known. An effect replay must not lose it or
  // ask for a second one.
  useEffect(() => {
    if (mountCheckStartedRef.current) return;
    mountCheckStartedRef.current = true;
    void enqueueSessionCheck();
  }, [enqueueSessionCheck]);

  // A page restored from the back/forward cache keeps its old React state.
  // Re-ask the server so a session revoked by logout cannot reappear — in
  // preview and forced mode too, where there is still a real cookie to ask
  // about and nothing local may answer for it.
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      // Raising the ask closes the derived gate on its own, *before* any check
      // runs: until GET /session confirms the session, the restored protected
      // view is unverified, so RequireSession must hide it instead of trusting
      // the cached render. If an operation owns the queue the ask coalesces
      // into a re-check that runs once the queue drains, and — because the ask
      // is counted, not flagged — a check already in flight cannot answer it.
      // A native pageshow listener is outside React: commit concealment before
      // dispatch returns or the queued fetch callback can inspect the DOM.
      flushSync(() => {
        void refreshSession();
      });
    };
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, [refreshSession]);

  /**
   * A tab brought back to the front *without* a persisted `pageshow` — switched
   * away from and back, or left for another application — keeps every byte of
   * its React state and its query cache. Inside the client's 30s staleTime
   * window nothing re-asks the server, so a session revoked, expired or put
   * under a password-change obligation while the tab was in the background
   * stayed invisible, and the records read under it stayed on screen (W4 gate,
   * *Minor*).
   *
   * The revalidation is deliberately *quiet*: it does not raise an ask, so the
   * derived gate stays open and the page does not blank to "Checking your
   * session…" on every tab switch. Concealment does not depend on the gate —
   * `writeKnowledge` clears the whole query cache the moment the answer is a
   * confirmed absence or an account that owes a password change, and the guards
   * then move the visitor to `/login` or `/change-password`. A persisted
   * `pageshow` keeps its gate-closing ask: a restored page is an unverified
   * render, while a tab that merely lost focus has been running all along.
   */
  useEffect(() => {
    const revalidateFront = () => {
      // A login or logout owns the queue: its own answer is the authority on the
      // session, and a read sent now could sit in front of a revocation.
      if (pendingMutationsRef.current > 0) return;
      // A change-password POST renders its own form and is in flight; nothing
      // here may queue work in front of it or re-ask the session it is about to
      // invalidate itself.
      if (changePasswordControllerRef.current) return;
      // An answer is already owed (the mount check, a pageshow, a 401
      // reconciliation): that check will speak for this moment too.
      if (gateIsClosed() || recheckQueuedRef.current) return;
      const { user } = knowledgeRef.current;
      // Nobody is signed in, or the viewer is a preview standing over no claim
      // about the server. Preview is entered deliberately and may not be ended
      // by a tab switch.
      if (!user || user.isMocked) return;
      void enqueueSessionCheck();
      // The visible reads, not just the session: a 403 the backend would now
      // give is only seen by asking. `refetchType: "active"` refetches the
      // mounted observers whatever their staleTime, and leaves the rest to be
      // re-asked by whichever page mounts them next.
      //
      // **Every** read family, from the one registry `useScopedQuery` is typed
      // against. This was `["w3"]` alone, so the delivery reads — a whole second
      // namespace — were never re-asked: a manager whose project access was
      // withdrawn while the tab sat in the background came back to a re-checked
      // session and the cached project still on screen, with its write controls
      // drawn from the `allowed_actions` of the old read.
      for (const namespace of READ_NAMESPACES) {
        void queryClient?.invalidateQueries({ queryKey: [namespace], refetchType: "active" });
      }
    };
    /**
     * One revalidation per return to the front. Switching tabs fires `blur`
     * then `visibilitychange`, and coming back fires `visibilitychange` then
     * `focus`; switching applications fires only `blur` / `focus`. Tracking
     * whether this tab is *away* is what coalesces the pair — the first event to
     * find it away revalidates and marks it back, and the second finds nothing
     * to do.
     */
    const onHidden = () => { atFrontRef.current = false; };
    const onVisible = () => {
      if (atFrontRef.current) return;
      atFrontRef.current = true;
      revalidateFront();
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === "hidden") onHidden();
      else onVisible();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("blur", onHidden);
    window.addEventListener("focus", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("blur", onHidden);
      window.removeEventListener("focus", onVisible);
    };
  }, [enqueueSessionCheck, gateIsClosed, queryClient]);

  /* ---------------------------------------------------------------------- */
  /* Mutations                                                               */
  /* ---------------------------------------------------------------------- */

  const login = useCallback(
    (username: string, password: string): Promise<AuthUser> => {
      const id = (mutationSeqRef.current += 1);
      pendingMutationsRef.current += 1;
      syncGate();
      // A fresh attempt supersedes whatever the previous ones had to say; a
      // sign-out failure is a different channel and is left standing.
      clearLoginFeedbackThrough(id - 1);
      // They are acting on the "sign in again" notice, so it has been read —
      // and so is the explanation left by a change nobody could vouch for.
      setPasswordChangedNotice(false);
      setPasswordChangeMessage(null);
      return enqueue(async () => {
        loginRecoveryRef.current = null;
        const forced = mockAuthForced();
        // Only knowledge captured at the *start* may be called "prior": the
        // mount default, a missing user or an unavailable GET are not proof
        // that no session existed.
        const priorSession = knowledgeRef.current.serverSession;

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
          writeKnowledge({
            user,
            serverSession: "confirmed-present",
            previewOffered: forced,
            apiUnreachable: false,
            sessionTimedOut: false,
          });
          // This attempt succeeded, so no sign-in failure it or an earlier
          // attempt raised is worth showing any more — and neither is a
          // sign-out failure from before it. That holds on the reconciliation
          // path too: a login that worked retires the old "could not sign out"
          // whether or not the gate is still closed behind other work.
          clearLoginFeedbackThrough(id);
          clearLogoutFeedbackThrough(id);
          if (otherWorkPending()) {
            // Another mutation is queued behind this one, or a server answer is
            // still owed. This 200 proves a cookie was minted, not that it is
            // the one left standing when the queue drains — "authenticated"
            // here would be a guess, and the session answer may well be a 401.
            // So ask, and let GET /session have the last word; the derived gate
            // keeps protected content hidden in the meantime.
            void askForSessionCheck();
          } else {
            syncGate();
          }
          return user;
        }

        // The caller is owed the rejection, and so is the form — which the gate
        // may unmount before it can show anything.
        recordLoginFeedback(id, "failure", failure);

        if (provesNoSessionWasWritten(failure)) {
          // The server answered the credentials themselves: *this attempt*
          // minted nothing. What that means for the session depends entirely on
          // what was known when the attempt started.
          if (priorSession === "confirmed-absent") {
            // Nothing existed before and nothing was created: still absent.
            applyConfirmedAbsence(knowledgeRef.current.previewOffered);
          }
          // A confirmed session is not ended by a rejected password, and
          // unknown may not become absent from this response.
          if (priorSession === "unknown" || otherWorkPending()) {
            void askForSessionCheck();
          } else {
            syncGate();
          }
        } else {
          // A malformed 2xx, a 5xx, a network error: a cookie may have been
          // written and the response lost. Reconcile behind the gate rather
          // than claiming a signed-out state the server never gave.
          loginRecoveryRef.current = { id };
          applyUncertain(undefined, apiWasUnreachable(failure));
          void askForSessionCheck();
        }
        throw failure;
      });
    },
    [
      applyConfirmedAbsence,
      applyUncertain,
      askForSessionCheck,
      clearLoginFeedbackThrough,
      clearLogoutFeedbackThrough,
      enqueue,
      otherWorkPending,
      recordLoginFeedback,
      syncGate,
      writeKnowledge,
    ],
  );

  const logout = useCallback((): Promise<void> => {
    pendingLogoutsRef.current += 1;
    signOutRequestsRef.current += 1;
    sessionControllerRef.current?.abort();
    // A change-password POST holds the serialized queue, so a hung one would
    // hold the sign-out behind it for its whole deadline. Signing out wins:
    // the POST is given up here and whatever it says afterwards publishes
    // nothing (see `changePassword`).
    changePasswordControllerRef.current?.abort();
    const id = (mutationSeqRef.current += 1);
    pendingMutationsRef.current += 1;
    syncGate();
    return enqueue(async () => {
      loginRecoveryRef.current = null;
      previewSignOutRef.current = null;
      const forced = mockAuthForced();
      // Read when the sign-out actually executes, not when it was requested:
      // whatever the queue left standing is the session being signed out of.
      const fromPreview = knowledgeRef.current.user?.isMocked === true;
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
        // session may still be live, so claim nothing and let the caller
        // surface "could not sign out" rather than faking success.
        if (data?.logged_out !== true) {
          failure = new ApiError("Logout did not confirm that the session was ended.", {
            status: 200,
            code: "malformed_logout_response",
          });
        }
      } catch (error) {
        failure = error;
      }
      pendingMutationsRef.current -= 1;
      pendingLogoutsRef.current -= 1;

      if (!failure) {
        // A confirmed revocation is the one answer that establishes absence.
        setCsrfToken(null);
        writeKnowledge({
          user: null,
          serverSession: "confirmed-absent",
          previewOffered: forced,
          apiUnreachable: false,
          sessionTimedOut: false,
        });
        clearLogoutFeedbackThrough(id);
        if (otherWorkPending()) void askForSessionCheck();
        else syncGate();
        return;
      }

      // A preview sign-out the server answered 401: there was no bearer and no
      // session, so the POST this invariant requires had nothing to revoke.
      // That is a *likely* success, not a proven one — this browser's answer is
      // not the whole world — so the feedback waits on `GET /session` while the
      // preview itself ends either way: they asked to sign out, and a MOCKED
      // viewer is this browser's own presentation, never a claim about a cookie.
      const previewMissingSession =
        fromPreview && failure instanceof ApiError && failure.status === 401;

      // Every other outcome — a 401, a 403, a 5xx, a network error, a 2xx that
      // never confirmed — leaves the revocation unconfirmed. The POST may well
      // have ended the session before its answer was lost, so hold the gate and
      // let a fresh GET /session say what the cookie is, rather than leaving a
      // stale "authenticated" standing or guessing "signed out".
      applyUncertain(undefined, apiWasUnreachable(failure), {
        dropPreview: previewMissingSession,
      });
      if (previewMissingSession) previewSignOutRef.current = { id };
      else recordLogoutFailure(id);
      void askForSessionCheck();
      throw failure;
    });
  }, [
    applyUncertain,
    askForSessionCheck,
    clearLogoutFeedbackThrough,
    enqueue,
    otherWorkPending,
    recordLogoutFailure,
    syncGate,
    writeKnowledge,
  ]);

  /**
   * A refusal told us this account owes a new password. No `GET /session` is
   * asked for: the server already answered, and a recheck would close the gate,
   * remount the page behind it and re-ask the very read that was refused — the
   * recheck loop the W3 401 path had to be bounded against. Setting the same
   * value again is a no-op, so repeated refusals cannot cycle either.
   */
  const requirePasswordChange = useCallback(() => {
    setRefusedForPasswordChange(true);
  }, []);

  const clearPasswordChangeMessage = useCallback(() => {
    setPasswordChangeMessage(null);
  }, []);

  const changePassword = useCallback(
    (currentPassword: string, newPassword: string): Promise<void> => {
      // This attempt supersedes whatever the previous one could not confirm.
      // Cleared here rather than inside the queued body, so the form's own
      // message is not outranked by a stale explanation while it waits a turn.
      setPasswordChangeMessage(null);
      /**
       * Sign-outs already requested when the visitor pressed Change password.
       * Captured *here*, not inside the body: the queue may be held by someone
       * else (a return-to-front revalidation, a session check), and a sign-out
       * pressed while this waits its turn has no controller to abort yet — read
       * at execution time it would already be counted, and the POST would go
       * out behind the sign-out and hold revocation for its whole deadline.
       * Any later sign-out is the visitor leaving, and it decides where they
       * land, so nothing below may publish knowledge, copy or a reconciliation
       * over it; that is read at settle time, because that is when this POST
       * would write.
       */
      const signOutsAtRequest = signOutRequestsRef.current;
      const signOutIntervened = () => signOutRequestsRef.current !== signOutsAtRequest;
      // Queued like every other auth call, so it cannot interleave with a
      // session check — but deliberately *not* counted as a pending mutation:
      // the derived gate would unmount the form mid-submit, and the form owns
      // its own pending state (and its own fields, which are the password).
      return enqueue(async () => {
        const forced = mockAuthForced();
        if (signOutIntervened()) {
          // They asked to leave while this sat in the queue. Nothing has been
          // sent, so there is nothing to confirm, reconcile or give up: the
          // request is discarded unsent and the sign-out behind it runs next.
          // 408 is the neutral status — this proves nothing about the password
          // and claims nothing about the API (see the deadline below).
          throw new ApiError("The password change was not sent: you asked to sign out.", {
            status: 408,
            code: "change_password_cancelled",
          });
        }
        const controller = new AbortController();
        changePasswordControllerRef.current = controller;
        /** Our deadline fired, as opposed to a sign-out giving this POST up. */
        let timedOut = false;
        const deadline = setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, CHANGE_PASSWORD_TIMEOUT_MS);
        try {
          const { data } = await apiFetch<{ password_changed?: boolean } | null>(
            `${AUTH_BASE}/change-password`,
            {
              method: "POST",
              // One signal for fetch *and* the body read (api.ts `withAbort`),
              // so a response whose body never arrives is bounded too.
              signal: controller.signal,
              // apiFetch attaches X-CSRF-Token from the cookie, then the
              // in-memory login token. The passwords are arguments and nothing
              // keeps them: no storage, no provider state, no log.
              body: JSON.stringify({
                current_password: currentPassword,
                new_password: newPassword,
              }),
            },
          );
          // A response already queued as a microtask may race the abort.
          controller.signal.throwIfAborted();
          // A 2xx that does not confirm is not a change — same rule as logout.
          if (data?.password_changed !== true) {
            throw new ApiError("The password change was not confirmed.", {
              status: 200,
              code: "malformed_change_password_response",
            });
          }
        } catch (cause) {
          /**
           * Our own deadline is *nobody's* answer, so it may not be reported as
           * the unreachable API an aborted `fetch()` looks like (api.ts wraps
           * every transport failure as status 0). 408 is the neutral status the
           * reconciliation below already reads as "this proves nothing":
           * `changePasswordWasRefused` excludes it deliberately, and
           * `apiWasUnreachable` leaves it alone.
           */
          const error =
            timedOut && !signOutIntervened()
              ? new ApiError("The password change timed out.", {
                  status: 408,
                  code: "change_password_timeout",
                })
              : cause;
          if (signOutIntervened()) {
            // Signing out wins. The sign-out publishes its own outcome — a
            // confirmed absence, or its own reconciliation — and this POST may
            // not reopen the change-password screen behind it, claim a failure
            // it cannot prove, or start a second session check. The caller
            // still hears about it, and no POST is ever sent again.
            throw error;
          }
          if (error instanceof ApiError && error.status === 401) {
            // Normal session handling: a mutation's 401 is not an answer about
            // the cookie, so hold nothing and let GET /session have the word.
            applyUncertain(undefined, false);
            void askForSessionCheck();
          } else if (!changePasswordWasRefused(error)) {
            // Nobody answered about *this request*: a dead socket, a gateway, a
            // 5xx, or a 2xx that never confirmed. The server may have changed
            // the password and revoked every session for the account before the
            // response was lost, so the UI may not keep standing on an
            // authenticated state it has no evidence for — and may not retry the
            // POST either, which could change a password a second time. Exactly
            // the login/logout reconciliation: drop to unknown, hold the gate,
            // and let one fresh GET /session say what the cookie is.
            passwordChangeRecoveryRef.current = { id: (mutationSeqRef.current += 1) };
            setPasswordChangeMessage(PASSWORD_CHANGE_UNVERIFIED_MESSAGES.checking);
            applyUncertain(undefined, apiWasUnreachable(error));
            void askForSessionCheck();
          }
          throw error;
        } finally {
          clearTimeout(deadline);
          if (changePasswordControllerRef.current === controller) {
            changePasswordControllerRef.current = null;
          }
        }
        // Confirmed. The backend revoked every session for this account and
        // cleared the cookies, so this browser is signed out: the memory token
        // is dead, and `writeKnowledge` clears the query cache as it publishes
        // the confirmed absence.
        setCsrfToken(null);
        setRefusedForPasswordChange(false);
        setPasswordChangedNotice(true);
        setPasswordChangeMessage(null);
        if (signOutIntervened()) {
          // The change went through, so the visitor is told which password to
          // use next — but the *session* state belongs to the sign-out they
          // asked for, which is about to publish its own answer.
          return;
        }
        writeKnowledge({
          user: null,
          serverSession: "confirmed-absent",
          previewOffered: forced,
          apiUnreachable: false,
          sessionTimedOut: false,
        });
      });
    },
    [applyUncertain, askForSessionCheck, enqueue, writeKnowledge],
  );

  const loginAsMockedPreview = useCallback(
    (username = "preview"): boolean => {
      const forced = mockAuthForced();
      // A production build has no preview to enter, whatever the server said
      // and whatever `VITE_MOCK_AUTH` was set to at build time.
      if (!previewAvailable()) return false;
      // Preview is only legitimate when the backend could not be reached or the
      // build configures it; otherwise it would fake a session the guard trusts.
      if (!forced && !knowledgeRef.current.previewOffered) return false;
      // Refuse while the gate is closed — a real login or logout is queued or
      // running, or a `GET /session` answer is still owed. Whatever is in there
      // owns the session that stands when the queue drains, and a preview
      // written over the top of it would hide a real obligation (the round-4
      // Critical: a 200 behind the gate followed by a preview, then a sign-out
      // that never reached the server). Forced mode is no exception.
      if (gateIsClosed()) return false;
      // Knowledge, the CSRF fallback and any retained feedback all survive:
      // preview is a presentation, not an answer about the cookie, and it may
      // not consume a session ask or erase a revocation obligation.
      writeKnowledge((previous) => ({
        ...previous,
        user: {
          id: username,
          username,
          displayName: "Preview (MOCKED)",
          role: "viewer",
          mustChangePassword: false,
          isMocked: true,
        },
      }));
      return true;
    },
    [gateIsClosed, writeKnowledge],
  );

  const value = useMemo<AuthContextValue>(() => {
    const isPreview = knowledge.user?.isMocked === true;
    const confirmedRealUser =
      knowledge.serverSession === "confirmed-present" &&
      knowledge.user !== null &&
      !knowledge.user.isMocked;

    // While a mutation is queued or an ask is unanswered, what is on screen may
    // not be trusted, so protected views stay behind the gate. Once it opens,
    // settled-but-unknown knowledge is "unavailable": a recovery screen, not a
    // claim that the visitor is signed out.
    const status: AuthState["status"] = gateClosed
      ? "loading"
      : isPreview || confirmedRealUser
        ? "authenticated"
        : knowledge.serverSession === "confirmed-absent"
          ? "unauthenticated"
          : "unavailable";

    return {
      user: knowledge.user,
      status,
      serverSession: knowledge.serverSession,
      isMocked: isPreview || (knowledge.user === null && knowledge.previewOffered),
      // The cookie first (the server may have rotated it), then the token login
      // left in memory. A preview or an unverified session has no CSRF to give,
      // which does not erase the transport fallback.
      csrfToken: confirmedRealUser ? (readCsrfCookie() ?? getCsrfToken()) : null,
      login,
      logout,
      refreshSession,
      loginAsMockedPreview,
      isAuthMutating,
      // An outage outranks the configuration: when the API really did not
      // answer, that is the more useful true thing to say. A timeout is not an
      // outage, though — we stopped waiting, and the server may be fine.
      previewReason: knowledge.apiUnreachable
        ? "unreachable"
        : knowledge.sessionTimedOut
          ? "timeout"
          : mockAuthForced()
            ? "configured"
            : "unverified",
      logoutError: logoutFeedback?.message ?? null,
      clearLogoutError,
      loginError: loginFeedback?.kind === "failure" ? loginFeedback.error : null,
      clearLoginError,
      // A preview viewer owes nothing: it authenticates nobody, reads nothing
      // real and can change no password.
      passwordChangeRequired:
        !isPreview &&
        knowledge.user !== null &&
        (knowledge.user.mustChangePassword === true || refusedForPasswordChange),
      requirePasswordChange,
      changePassword,
      passwordChangedNotice,
      passwordChangeMessage,
      clearPasswordChangeMessage,
    };
  }, [
    knowledge,
    gateClosed,
    login,
    logout,
    refreshSession,
    loginAsMockedPreview,
    isAuthMutating,
    logoutFeedback,
    clearLogoutError,
    loginFeedback,
    clearLoginError,
    refusedForPasswordChange,
    requirePasswordChange,
    changePassword,
    passwordChangedNotice,
    passwordChangeMessage,
    clearPasswordChangeMessage,
  ]);

  return (
    <AuthContext.Provider value={value}>
      {/* One copy, above both route gates: a reconciliation can land on either
          screen, and a message either screen owned would go down with it. */}
      <AuthFeedbackBanner
        login={loginFeedback}
        logout={logoutFeedback}
        unverified={!gateClosed && knowledge.serverSession === "unknown"}
        timedOut={knowledge.sessionTimedOut}
        onCheckSession={() => {
          void refreshSession();
        }}
        onDismissLogin={clearLoginError}
        onDismissLogout={clearLogoutError}
      />
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used inside an <AuthProvider>.");
  }
  return context;
}

/**
 * User-facing copy for the auth feedback the provider retains.
 *
 * It lives here rather than on a screen because one shared banner — mounted
 * inside the auth provider, above both route gates — renders it: a failure
 * raised on the login form may well be shown on the shell after a
 * reconciliation, and the other way round, so the wording cannot belong to
 * either screen.
 *
 * Server text is only ever *matched* against, never shown, so internal details
 * cannot leak into the banner.
 */
import { ApiError } from "./api";

export const MESSAGES = {
  rateLimited: "Too many attempts — please wait a minute before trying again.",
  disabled: "This account is disabled. Contact an administrator.",
  invalid: "Invalid username or password.",
  generic: "Something went wrong. Please try again.",
} as const;

/** Copy for a sign-out that did not go through. */
export const LOGOUT_FAILED_MESSAGE = "Could not sign out right now. Please try again.";

/**
 * A sign-in whose response could not be read, followed by a session check that
 * found a real session. It does not claim the submitted credentials created
 * that session — only that one is standing.
 */
export const LOGIN_RECOVERED_MESSAGE =
  "The sign-in response could not be verified. An active session was confirmed.";

/** Shown on the sign-in screen after a completed change: every session for the
 * account was revoked server-side, so signing in again is the next step. */
export const PASSWORD_CHANGED_MESSAGE =
  "Your password was changed. Sign in again with your new password.";

/** Copy for a change-password failure. Only the status is read — server text is
 * matched at most, never shown, so nothing internal reaches the screen. */
export const PASSWORD_CHANGE_MESSAGES = {
  wrongCurrent: "That current password is not correct.",
  // The policy the server actually enforces: at least 6 characters, and at most
  // 72 UTF-8 bytes, because `new_password` is hashed with bcrypt. The old copy
  // said "between 6 and 300 characters", which is the *current* password's
  // bound and would send the visitor back with a password the server refuses.
  rejected:
    "That new password was not accepted. Use at least 6 characters, and at most 72 UTF-8 bytes.",
  generic: "Could not change your password right now. Please try again.",
} as const;

/**
 * A `POST /auth/change-password` whose outcome is unknown: a network failure, a
 * timeout, a 5xx, or a 2xx that never confirmed. The backend may well have
 * changed the password and revoked every session for the account before the
 * answer was lost, so none of this copy claims the change failed — and no retry
 * is sent on the visitor's behalf. `GET /session` decides which line they get,
 * exactly as it does for an uncertain sign-in or sign-out.
 */
export const PASSWORD_CHANGE_UNVERIFIED_MESSAGES = {
  /** The POST has settled with no answer and the session check is in flight. */
  checking: "Could not confirm whether your password was changed. Checking your session…",
  /** `GET /session` found the session still standing: it most likely did not go through. */
  sessionActive:
    "Could not confirm whether your password was changed. Your session is still active, " +
    "so it probably was not — check the details and submit again if you still need to.",
  /** The session is gone, which is what a completed change does. Shown on sign-in. */
  signedOut:
    "Your session has ended, and your password may have been changed. Sign in again — " +
    "with your new password if the change went through, or your current one if it did not.",
  /** The check settled with no answer either, so nothing is known about either fact. */
  unknown:
    "Could not confirm whether your password was changed, and your session could not be " +
    "verified. Your password may have been changed, so try the new one when you sign in.",
} as const;

export function messageForPasswordChangeError(error: unknown): string {
  if (!(error instanceof ApiError)) return PASSWORD_CHANGE_MESSAGES.generic;
  if (error.status === 400) return PASSWORD_CHANGE_MESSAGES.wrongCurrent;
  if (error.status === 422) return PASSWORD_CHANGE_MESSAGES.rejected;
  if (error.status === 429) return MESSAGES.rateLimited;
  return PASSWORD_CHANGE_MESSAGES.generic;
}

/**
 * Which field a rejected change-password submit is about, so focus can be moved
 * to the thing that needs fixing instead of being left on the submit button
 * that was disabled while the request was in flight (QA `sigma-w4-gate` §7
 * Obs. B: focus dropped to `<body>`, and the first field was four tabs away).
 *
 * Read off the same statuses as the copy above, so the two cannot drift. `null`
 * means no one field is to blame — a rate limit, a 404, a 5xx — and the message
 * itself is then where focus belongs.
 */
export function fieldForPasswordChangeError(error: unknown): "current" | "next" | null {
  if (!(error instanceof ApiError)) return null;
  if (error.status === 400) return "current";
  if (error.status === 422) return "next";
  return null;
}

/** Settled, but with no answer about the session cookie either way. */
export const SESSION_UNVERIFIED_MESSAGE =
  "Your server session could not be verified. A session may still be active.";

/**
 * The same settled-but-unknown state, reached because *this app* stopped
 * waiting. Saying the API is unreachable would be a claim about the server that
 * an aborted request cannot support: in QA's run the API was serving every other
 * route while one `GET /session` was held open.
 */
export const SESSION_TIMED_OUT_MESSAGE =
  "The session check timed out. A session may still be active.";

/** Map a sign-in failure onto user-facing copy. */
export function messageForError(error: unknown): string {
  if (!(error instanceof ApiError)) return MESSAGES.generic;

  if (error.status === 429) return MESSAGES.rateLimited;

  if (error.status === 403) {
    const haystack = `${error.message} ${error.rawDetail ?? ""}`.toLowerCase();
    if (haystack.includes("account is disabled")) return MESSAGES.disabled;
  }

  if (error.status === 401) return MESSAGES.invalid;

  return MESSAGES.generic;
}

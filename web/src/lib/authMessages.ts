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
  rejected: "That new password was not accepted. Use between 6 and 300 characters.",
  generic: "Could not change your password right now. Please try again.",
} as const;

export function messageForPasswordChangeError(error: unknown): string {
  if (!(error instanceof ApiError)) return PASSWORD_CHANGE_MESSAGES.generic;
  if (error.status === 400) return PASSWORD_CHANGE_MESSAGES.wrongCurrent;
  if (error.status === 422) return PASSWORD_CHANGE_MESSAGES.rejected;
  if (error.status === 429) return MESSAGES.rateLimited;
  return PASSWORD_CHANGE_MESSAGES.generic;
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

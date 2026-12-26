/**
 * Direction B "Paper Desk" login screen.
 *
 * A single record card on the paper canvas: page title, two labelled fields,
 * one prominent action, and a status banner that speaks plainly about what went
 * wrong without repeating anything the server said about its internals.
 */
import { useId, useState, type CSSProperties, type FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { ApiError } from "../lib/api";
import { useAuth } from "../lib/auth";
import { safeNextPath } from "../lib/redirect";

const MESSAGES = {
  rateLimited: "Too many attempts — please wait a minute before trying again.",
  disabled: "This account is disabled. Contact an administrator.",
  invalid: "Invalid username or password.",
  generic: "Something went wrong. Please try again.",
} as const;

/**
 * Map a failure onto user-facing copy. Server text is only ever *matched*
 * against, never shown, so internal details cannot leak into the banner.
 */
function messageForError(error: unknown): string {
  if (!(error instanceof ApiError)) return MESSAGES.generic;

  if (error.status === 429) return MESSAGES.rateLimited;

  if (error.status === 403) {
    const haystack = `${error.message} ${error.rawDetail ?? ""}`.toLowerCase();
    if (haystack.includes("account is disabled")) return MESSAGES.disabled;
  }

  if (error.status === 401) return MESSAGES.invalid;

  return MESSAGES.generic;
}

/* Paper Desk roles, applied inline so the screen is correct on its own. The
   component classes (.record/.field/.action) still carry the shared geometry. */
const styles: Record<string, CSSProperties> = {
  page: {
    minBlockSize: "100dvh",
    display: "grid",
    placeItems: "center",
    padding: "var(--sp-5, 20px)",
    background: "var(--canvas)",
    color: "var(--ink)",
  },
  card: {
    inlineSize: "min(420px, 100%)",
    display: "grid",
    gap: "var(--sp-4, 16px)",
    borderRadius: "var(--r-record)",
    background: "var(--surface)",
  },
  title: { margin: 0, fontSize: "var(--fs-page-title, 28px)", lineHeight: "var(--lh-page-title, 36px)" },
  lede: { margin: 0, color: "var(--secondary)", fontSize: "var(--fs-support, 13px)" },
  form: { display: "grid", gap: "var(--sp-4, 16px)" },
  fieldRow: { display: "grid", gap: "var(--sp-1, 4px)" },
  label: { fontSize: "var(--fs-support, 13px)", fontWeight: 600 },
  input: { borderRadius: "var(--r-field)" },
  submit: { inlineSize: "100%", borderRadius: "var(--r-action)" },
  status: {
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
  /* The banner is retained by the provider, so it can outlive the attempt that
     raised it: the visitor needs a way to put it away. */
  dismiss: { flex: "none" },
  note: {
    margin: 0,
    paddingBlockStart: "var(--sp-4, 16px)",
    borderBlockStart: "1px solid var(--divider)",
    color: "var(--secondary)",
    fontSize: "var(--fs-micro, 12px)",
    lineHeight: "var(--lh-micro, 16px)",
  },
  mocked: {
    display: "grid",
    gap: "var(--sp-2, 8px)",
    padding: "var(--sp-3, 12px) var(--sp-4, 16px)",
    borderRadius: "var(--r-action)",
    border: "1px solid var(--attention)",
    background: "var(--attention-bg)",
    color: "var(--attention)",
    fontSize: "var(--fs-support, 13px)",
  },
  badge: {
    justifySelf: "start",
    padding: "2px 8px",
    borderRadius: "var(--r-chip, 6px)",
    background: "#6b1d8a",
    color: "#ffffff",
    fontSize: "var(--fs-micro, 12px)",
    fontWeight: 700,
    letterSpacing: "0.04em",
  },
};

export default function LoginPage({ onSignedIn }: { onSignedIn?: () => void } = {}) {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const nextPath = safeNextPath(searchParams.get("next"));
  const {
    login,
    loginAsMockedPreview,
    isMocked,
    isAuthMutating,
    loginError,
    clearLoginError,
  } = useAuth();

  const usernameId = useId();
  const passwordId = useId();
  const errorId = useId();

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);

  /**
   * The failure lives in the auth provider, not here: an outcome that cannot
   * prove no cookie was written reconciles against GET /session behind the
   * loading gate, and that gate unmounts this form (RedirectIfSignedIn shows
   * SessionLoading while the status is "loading"). A component-local message
   * would go down with it and the form would come back blank. The wording still
   * belongs to this screen, so the provider keeps the raw error.
   */
  const error = loginError ? messageForError(loginError) : null;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;

    setSubmitting(true);
    try {
      // `login` clears the retained failure as the attempt starts.
      await login(username, password);
      onSignedIn?.();
      navigate(nextPath, { replace: true });
    } catch {
      // Nothing to do: the provider retains the failure for the banner above,
      // which survives the reconciliation gate remounting this form.
    } finally {
      setSubmitting(false);
    }
  }

  function handlePreview() {
    // The provider refuses preview while a real login or logout is still in
    // play, or once one has minted a server session: only navigate if it
    // actually granted the preview, so this never leaves the visitor on a
    // guarded route with no session behind it.
    if (!loginAsMockedPreview()) return;
    onSignedIn?.();
    navigate(nextPath, { replace: true });
  }

  return (
    <main style={styles.page}>
      <div className="record" style={styles.card}>
        <header style={{ display: "grid", gap: "var(--sp-1, 4px)" }}>
          <h1 style={styles.title}>Sign in to Sigma</h1>
          <p style={styles.lede}>Use your Sigma platform account.</p>
        </header>

        {error ? (
          <div className="status" role="alert" style={styles.status}>
            {/* The id sits on the message, not the row, so the fields'
                aria-describedby does not read the Dismiss button aloud. */}
            <span id={errorId}>{error}</span>
            <button
              type="button"
              className="action action--quiet action--small"
              style={styles.dismiss}
              onClick={clearLoginError}
            >
              Dismiss
            </button>
          </div>
        ) : null}

        <form style={styles.form} onSubmit={handleSubmit} noValidate>
          <div style={styles.fieldRow}>
            <label htmlFor={usernameId} style={styles.label}>
              Username
            </label>
            <input
              id={usernameId}
              className="field"
              style={styles.input}
              name="username"
              type="text"
              autoComplete="username"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              required
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? errorId : undefined}
              disabled={submitting}
            />
          </div>

          <div style={styles.fieldRow}>
            <label htmlFor={passwordId} style={styles.label}>
              Password
            </label>
            <input
              id={passwordId}
              className="field"
              style={styles.input}
              name="password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? errorId : undefined}
              disabled={submitting}
            />
          </div>

          <button
            type="submit"
            className="action"
            style={styles.submit}
            disabled={submitting}
            aria-busy={submitting}
          >
            {submitting ? "Signing in…" : "Sign in"}
          </button>
        </form>

        {isMocked ? (
          <div style={styles.mocked}>
            <span style={styles.badge}>MOCKED</span>
            <span>
              The Sigma API is not reachable from this browser, so nothing here is real
              data. Preview mode signs in no one and changes nothing on the server.
            </span>
            {/* Disabled while a real sign-in or sign-out is still in play: it
                may already have minted a session cookie, and preview must not
                be offered as a way around it. */}
            <button
              type="button"
              className="action action--quiet"
              onClick={handlePreview}
              disabled={submitting || isAuthMutating}
            >
              Continue in preview (MOCKED)
            </button>
          </div>
        ) : null}

        <p style={styles.note}>
          ADR 0003: Sigma keeps your session in a server-side record referenced by an
          HttpOnly cookie. Writes are CSRF-protected with the{" "}
          <code>X-CSRF-Token</code> header, and no access token is ever written to
          browser storage.
        </p>
      </div>
    </main>
  );
}

/**
 * Glass Console login screen.
 *
 * The login panel is one of the three places glass is allowed (chrome, sheets,
 * this panel), and the only place the 72px orb, the --grad-sigma title and the
 * one gradient hero button appear. The ambient bubble field sits behind it in
 * the gutters, never under the copy.
 *
 * A single record card on the paper canvas: page title, two labelled fields and
 * one prominent action. What went wrong is *not* rendered here: the provider
 * retains sign-in and sign-out feedback and one shared banner above both route
 * gates renders it, because a reconciliation can unmount this form or land the
 * visitor on the shell instead.
 */
import { useId, useState, type CSSProperties, type FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { BubbleField } from "../app/BubbleField";
import { AUTH_SIGNIN_MESSAGE_ID, useAuth } from "../lib/auth";
import { PASSWORD_CHANGED_MESSAGE } from "../lib/authMessages";
import { safeNextPath } from "../lib/redirect";

/* Role tokens applied inline so the screen is correct on its own; the
   component classes (.field/.action) still carry the shared geometry. */
const styles: Record<string, CSSProperties> = {
  page: {
    position: "relative",
    minBlockSize: "100dvh",
    display: "grid",
    placeItems: "center",
    padding: "var(--sp-5, 20px)",
    /* No background here: `.app-shell::before` paints the aurora at z-index
       -1, which sits BEHIND this element's own background. The canvas colour
       is on <body>, where it belongs. */
    color: "var(--ink)",
  },
  /* The glass panel: --glass-fill plus the blur, an inset top specular edge
     and the float shadow, so the aurora and the bubbles read through it. */
  card: {
    position: "relative",
    zIndex: 2,
    inlineSize: "min(420px, 100%)",
    display: "grid",
    gap: "var(--sp-4, 16px)",
    padding: "var(--sp-6, 32px)",
    border: "1px solid var(--card-border)",
    borderRadius: "var(--r-record)",
    background: "var(--chrome-glass)",
    backdropFilter: "blur(26px) saturate(170%)",
    WebkitBackdropFilter: "blur(26px) saturate(170%)",
    boxShadow: "inset 0 1px 0 var(--chrome-edge), var(--shadow-float)",
  },
  /* The one gradient title a screen is allowed. */
  title: {
    margin: 0,
    fontSize: "var(--fs-page-title, 34px)",
    lineHeight: "var(--lh-page-title, 40px)",
    fontWeight: 700,
    letterSpacing: "-0.016em",
    backgroundImage: "var(--grad-sigma)",
    WebkitBackgroundClip: "text",
    backgroundClip: "text",
    color: "transparent",
  },
  lede: { margin: 0, color: "var(--secondary)", fontSize: "var(--fs-support, 13px)" },
  form: { display: "grid", gap: "var(--sp-4, 16px)" },
  fieldRow: { display: "grid", gap: "var(--sp-1, 4px)" },
  label: { fontSize: "var(--fs-support, 13px)", fontWeight: 600 },
  input: { borderRadius: "var(--r-field)" },
  submit: { inlineSize: "100%", minBlockSize: "44px" },
  note: {
    margin: 0,
    paddingBlockStart: "var(--sp-4, 16px)",
    borderBlockStart: "1px solid var(--divider)",
    color: "var(--secondary)",
    fontSize: "var(--fs-micro, 12px)",
    lineHeight: "var(--lh-micro, 16px)",
  },
  changed: {
    padding: "var(--sp-3, 12px) var(--sp-4, 16px)",
    borderRadius: "var(--r-action)",
    border: "1px solid var(--success, var(--accent))",
    background: "var(--success-bg, var(--accent-bg, var(--surface)))",
    color: "var(--success, var(--ink))",
    fontSize: "var(--fs-support, 13px)",
  },
  /* Not an error and not a success: something that may have happened. Attention
     roles, the same the preview notice uses, rather than the error red. */
  unverified: {
    padding: "var(--sp-3, 12px) var(--sp-4, 16px)",
    borderRadius: "var(--r-action)",
    border: "1px solid var(--attention)",
    background: "var(--attention-bg)",
    color: "var(--attention)",
    fontSize: "var(--fs-support, 13px)",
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
    previewReason,
    passwordChangedNotice,
    passwordChangeMessage,
  } = useAuth();

  const usernameId = useId();
  const passwordId = useId();

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);

  /**
   * Whether a sign-in failure is currently retained. The message itself is
   * rendered by the shared banner inside the provider — an outcome that cannot
   * prove no cookie was written reconciles against GET /session behind the
   * loading gate, and that gate unmounts this form, so a component-local
   * message would go down with it. The fields still have to point at it.
   */
  const hasError = Boolean(loginError);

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
    <main className="app-shell" style={styles.page}>
      <BubbleField />
      <div style={styles.card}>
        <header style={{ display: "grid", gap: "var(--sp-1, 4px)", justifyItems: "start" }}>
          <span className="sigma-orb" style={{ ["--orb" as string]: "72px" }} aria-hidden="true" />
          <h1 style={styles.title}>Sign in to Sigma</h1>
          <p style={styles.lede}>Use your Sigma platform account.</p>
        </header>

        {/* A completed password change revokes every session for the account,
            so the visitor arrives here signed out and owed an explanation. The
            provider holds it, not the router state, so any redirect that lands
            on this screen carries it. The next sign-in attempt clears it. */}
        {passwordChangedNotice ? (
          <div className="status" role="status" style={styles.changed}>
            {PASSWORD_CHANGED_MESSAGE}
          </div>
        ) : null}

        {/* A change whose outcome nobody could vouch for, reconciled against
            GET /session: the session is gone — which is what a completed change
            does — so they are here, and owed the "it may have gone through"
            explanation rather than the confirmed one above. */}
        {!passwordChangedNotice && passwordChangeMessage ? (
          <div className="status" role="status" style={styles.unverified}>
            {passwordChangeMessage}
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
              aria-invalid={hasError ? true : undefined}
              aria-describedby={hasError ? AUTH_SIGNIN_MESSAGE_ID : undefined}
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
              aria-invalid={hasError ? true : undefined}
              aria-describedby={hasError ? AUTH_SIGNIN_MESSAGE_ID : undefined}
              disabled={submitting}
            />
          </div>

          <button
            type="submit"
            className="action action--hero"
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
            {/* Why preview is offered, not what is known about the cookie: a
                403 leaves the session unknown but the API very much answered,
                and telling the visitor it is unreachable would be false. */}
            <span>
              {previewReason === "unreachable"
                ? "The Sigma API is not reachable from this browser, so nothing here is real data."
                : previewReason === "timeout"
                  ? "The session check timed out before the Sigma API answered, so nothing here is real data."
                  : previewReason === "configured"
                    ? "Preview mode is configured for this build, so nothing here is real data."
                    : "This preview could not be checked against the Sigma API, so nothing here is real data."}{" "}
              Preview mode signs in no one and changes nothing on the server.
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

/**
 * Temp-password screen: the one thing a visitor who owes the server a new
 * password can act on.
 *
 * It sits *outside* the app shell, on the same Glass Console panel as the
 * sign-in screen, because the shell may not be rendered at all while the
 * obligation stands — every W3 read behind it is refused with the same generic
 * 403 a denied area gets, which is exactly the dead end the QA follow-up found
 * (sigma-w3-gate/fe-followup §1b: "Page not found" on every page, and never a
 * word about the password).
 *
 * The three passwords live in component state and nowhere else: no storage, no
 * provider state, no query cache, no URL. They are arguments to one POST and go
 * away with the component.
 */
import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
} from "react";
import { flushSync } from "react-dom";

import { BubbleField } from "../app/BubbleField";
import { useAuth } from "../lib/auth";
import {
  fieldForPasswordChangeError,
  messageForPasswordChangeError,
} from "../lib/authMessages";

/**
 * The backend's own bounds for `POST /auth/change-password`.
 *
 * `new_password` is hashed with bcrypt, whose input is capped at 72 *bytes* —
 * not characters. A 40-character accented or emoji password is over the limit
 * at 80 bytes, so the length that matters here is the UTF-8 encoding's, and a
 * character count would send a password the server cannot accept.
 *
 * The *character* bounds are a separate measurement and are counted in Unicode
 * code points, not UTF-16 units: `"𝅘𝅥𝅮".repeat(3)` is three characters a person
 * typed but `.length === 6`, so a `.length` minimum waves it through, and a
 * `.length` maximum refuses a current password that is inside the server's
 * bound. `[...value]` iterates code points, which is what a person counts.
 */
const CURRENT_MAX = 300;
const NEW_MIN = 6;
const NEW_MAX_BYTES = 72;

const encoder = new TextEncoder();
const byteLength = (value: string) => encoder.encode(value).length;
/** Characters as a person counts them, not UTF-16 units. */
const charLength = (value: string) => [...value].length;

/* Mirrors the sign-in screen's Paper Desk roles, applied inline so the screen is
   correct on its own; .record/.field/.action carry the shared geometry. */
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
  /* The same glass panel the sign-in screen uses: this is chrome standing in
     for the shell, not a data surface. */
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
  title: {
    margin: 0,
    fontSize: "var(--fs-page-title, 28px)",
    lineHeight: "var(--lh-page-title, 36px)",
  },
  lede: { margin: 0, color: "var(--secondary)", fontSize: "var(--fs-support, 13px)" },
  form: { display: "grid", gap: "var(--sp-4, 16px)" },
  fieldRow: { display: "grid", gap: "var(--sp-1, 4px)" },
  label: { fontSize: "var(--fs-support, 13px)", fontWeight: 600 },
  input: { borderRadius: "var(--r-field)" },
  hint: { color: "var(--secondary)", fontSize: "var(--fs-micro, 12px)" },
  fieldError: { color: "var(--error)", fontSize: "var(--fs-micro, 12px)" },
  submit: { inlineSize: "100%", borderRadius: "var(--r-action)" },
  alert: {
    padding: "var(--sp-3, 12px) var(--sp-4, 16px)",
    borderRadius: "var(--r-action)",
    border: "1px solid var(--error)",
    background: "var(--error-bg)",
    color: "var(--error)",
    fontSize: "var(--fs-support, 13px)",
  },
  note: {
    margin: 0,
    paddingBlockStart: "var(--sp-4, 16px)",
    borderBlockStart: "1px solid var(--divider)",
    color: "var(--secondary)",
    fontSize: "var(--fs-micro, 12px)",
    lineHeight: "var(--lh-micro, 16px)",
  },
};

interface FieldErrors {
  current?: string;
  next?: string;
  confirm?: string;
}

/** Validation the server would answer 400/422 for, answered here first so the
 * temporary password is not sent on a trip that cannot succeed. */
function validate(current: string, next: string, confirm: string): FieldErrors {
  const errors: FieldErrors = {};
  if (current.length === 0) errors.current = "Enter your current password.";
  else if (charLength(current) > CURRENT_MAX) {
    errors.current = `Your current password cannot be longer than ${CURRENT_MAX} characters.`;
  }
  if (charLength(next) < NEW_MIN) {
    errors.next = `Your new password must be at least ${NEW_MIN} characters.`;
  } else if (byteLength(next) > NEW_MAX_BYTES) {
    // Named in bytes *and* explained, because 73 characters and 40 accented
    // characters both land here and only one of them looks too long.
    errors.next =
      `Your new password is too long. The limit is ${NEW_MAX_BYTES} bytes, and this one is ` +
      `${byteLength(next)} bytes: accented letters and emoji count as more than one byte each.`;
  } else if (next === current) {
    errors.next = "Your new password must be different from your current one.";
  }
  if (confirm !== next) errors.confirm = "The new passwords do not match.";
  return errors;
}

export default function ChangePasswordPage() {
  const { user, changePassword, logout, passwordChangeMessage } = useAuth();

  const currentId = useId();
  const nextId = useId();
  const confirmId = useId();
  const serverMessageId = useId();
  const nextHintId = useId();

  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  /** Inline errors, raised on submit and re-derived as the fields are edited. */
  const [errors, setErrors] = useState<FieldErrors>({});
  const [submitted, setSubmitted] = useState(false);
  /** What the server said, mapped to copy here — its own text is never shown. */
  const [serverMessage, setServerMessage] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [signingOut, setSigningOut] = useState(false);

  /* The fields themselves, so a rejected submit can put the caret in the first
     one that needs fixing instead of leaving it on a button whose press
     produced nothing a screen reader would announce. */
  const currentRef = useRef<HTMLInputElement>(null);
  const nextRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);
  /* The server's message, so focus can land on it when no single field is to
     blame. It is the only thing the submit produced, and a disabled button
     cannot hold focus. */
  const alertRef = useRef<HTMLDivElement>(null);
  /* Read inside the submit's `catch`, which runs long after the render that
     started it: a sign-out requested meanwhile owns the screen from then on,
     and this form may not claim the change failed over it. */
  const signingOutRef = useRef(false);

  /** Re-check after the first submit, so a corrected field clears as it is typed. */
  function revalidate(nextCurrent: string, nextNew: string, nextConfirm: string) {
    if (submitted) setErrors(validate(nextCurrent, nextNew, nextConfirm));
  }

  /**
   * Move focus to the first field in document order that has an error. Its
   * `aria-invalid` and its `aria-describedby` → error text are rendered in the
   * same commit, so focusing it is what announces the message: the error is
   * part of the field's own description rather than a note beside it.
   */
  function focusFirstInvalid(found: FieldErrors) {
    const target = found.current
      ? currentRef.current
      : found.next
        ? nextRef.current
        : found.confirm
          ? confirmRef.current
          : null;
    target?.focus();
  }

  const describedBy = (fieldError: string | undefined, errorId: string, extra?: string) =>
    [fieldError ? errorId : null, extra ?? null].filter(Boolean).join(" ") || undefined;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    // The one refusal of a second send. Nothing in this form takes the real
    // `disabled` attribute while the POST is out, because disabling the focused
    // element blurs it — and the element the visitor pressed is the submit
    // button on a click but one of the *fields* on Enter. Both stay focusable
    // (`aria-disabled` on the button, `readOnly` on the fields), so a second
    // press and a second Enter both arrive here, which is where they are
    // refused — exactly as Retry is handled in `components/w3/primitives.tsx`.
    if (pending || signingOut) return;
    setSubmitted(true);
    const found = validate(current, next, confirm);
    if (Object.keys(found).length > 0) {
      // Commit the errors *before* moving focus: the field has to carry its
      // `aria-invalid` and point at its message by the time it is focused, or
      // the visitor arrives on a field with nothing said about it.
      flushSync(() => {
        setErrors(found);
        setServerMessage(null);
      });
      focusFirstInvalid(found);
      return;
    }
    setErrors(found);

    setPending(true);
    setServerMessage(null);
    try {
      await changePassword(current, next);
      // Success unmounts this screen: every session for the account is revoked,
      // so the provider publishes a confirmed absence and the gate outside sends
      // the visitor to /login with the "sign in again" notice. Nothing is
      // navigated from here, and the fields go away with the component.
    } catch (error) {
      if (signingOutRef.current) {
        // They asked to leave while this was in flight. The sign-out decides
        // where they land and what they are told; this screen says nothing.
        setPending(false);
        return;
      }
      // Commit the message and let the fields be edited again *before* moving
      // focus, for the same reason the validation path does: the target has to
      // exist, and a field the visitor is sent to must accept the correction.
      flushSync(() => {
        setServerMessage(messageForPasswordChangeError(error));
        setPending(false);
      });
      const field = fieldForPasswordChangeError(error);
      const target =
        field === "current"
          ? currentRef.current
          : field === "next"
            ? nextRef.current
            : alertRef.current;
      // All three may be gone: an *unverified* outcome closes the auth gate,
      // which unmounts this form while the provider's own explanation travels
      // to whichever screen the session check settles on.
      target?.focus();
    }
  }

  async function handleSignOut() {
    if (signingOut) return;
    signingOutRef.current = true;
    setSigningOut(true);
    try {
      await logout();
    } catch {
      // The provider retains "could not sign out" and the shared banner above
      // both gates renders it; reconciliation decides where the visitor lands.
      signingOutRef.current = false;
      setSigningOut(false);
    }
  }

  /* The provider's explanation outranks this screen's own: it is the one the
     session check settled, and the only one that survives the gate remounting
     this form. A new attempt clears both before anything is sent. */
  const shownMessage = passwordChangeMessage ?? serverMessage;

  /* Where the keyboard stands after the gate remounts this form.
   *
   * The deadline — and any other *unverified* outcome — drops session knowledge
   * to unknown, which closes the auth gate: this form is unmounted while one
   * `GET /session` settles and remounted when the answer is "still signed in,
   * still owes a password". The focus the submit's `catch` put on the message
   * went with the old tree, so the keyboard is left on `<body>` and the
   * provider's explanation, the only thing that submit produced, is not in the
   * tab order either.
   *
   * Moved only from `<body>`: that is the signature of a focus dropped by an
   * unmount. Anywhere else is a place the visitor went — Sign out, a field they
   * are correcting — and may not be taken from them. Once per message, so a
   * later render does not pull the keyboard back from wherever they tabbed to.
   * A layout effect, so the restore is done before paint. */
  const focusedMessage = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (!shownMessage) {
      focusedMessage.current = null;
      return;
    }
    if (focusedMessage.current === shownMessage) return;
    focusedMessage.current = shownMessage;
    if (document.activeElement === document.body) alertRef.current?.focus();
  }, [shownMessage]);

  const currentErrorId = `${currentId}-error`;
  const nextErrorId = `${nextId}-error`;
  const confirmErrorId = `${confirmId}-error`;

  return (
    <main className="app-shell" style={styles.page}>
      <BubbleField />
      <div style={styles.card}>
        <header style={{ display: "grid", gap: "var(--sp-1, 4px)" }}>
          <h1 style={styles.title}>Set a new password</h1>
          <p style={styles.lede}>
            {user ? `Signed in as ${user.displayName}. ` : ""}
            Your account is using a temporary password, so Sigma is not available until you
            choose a new one.
          </p>
        </header>

        {shownMessage ? (
          <div
            className="status status--error"
            role="alert"
            id={serverMessageId}
            style={styles.alert}
            /* Focusable by script only: a rejected submit moves focus here when
               no one field is to blame, so the message is read out and the form
               is one Tab away. It is never in the tab order itself. */
            ref={alertRef}
            tabIndex={-1}
          >
            {shownMessage}
          </div>
        ) : null}

        <form style={styles.form} onSubmit={handleSubmit} noValidate>
          <div style={styles.fieldRow}>
            <label htmlFor={currentId} style={styles.label}>
              Current password
            </label>
            <input
              id={currentId}
              ref={currentRef}
              className="field"
              style={styles.input}
              name="current_password"
              type="password"
              autoComplete="current-password"
              required
              value={current}
              onChange={(event) => {
                setCurrent(event.target.value);
                revalidate(event.target.value, next, confirm);
              }}
              aria-invalid={errors.current ? true : undefined}
              aria-describedby={describedBy(errors.current, currentErrorId)}
              readOnly={pending || signingOut}
            />
            {errors.current ? (
              <span id={currentErrorId} style={styles.fieldError}>
                {errors.current}
              </span>
            ) : null}
          </div>

          <div style={styles.fieldRow}>
            <label htmlFor={nextId} style={styles.label}>
              New password
            </label>
            <input
              id={nextId}
              ref={nextRef}
              className="field"
              style={styles.input}
              name="new_password"
              type="password"
              autoComplete="new-password"
              required
              value={next}
              onChange={(event) => {
                setNext(event.target.value);
                revalidate(current, event.target.value, confirm);
              }}
              aria-invalid={errors.next ? true : undefined}
              aria-describedby={describedBy(errors.next, nextErrorId, nextHintId)}
              readOnly={pending || signingOut}
            />
            <span id={nextHintId} style={styles.hint}>
              At least {NEW_MIN} characters, and at most {NEW_MAX_BYTES} bytes — accented
              letters and emoji count as more than one byte each.
            </span>
            {errors.next ? (
              <span id={nextErrorId} style={styles.fieldError}>
                {errors.next}
              </span>
            ) : null}
          </div>

          <div style={styles.fieldRow}>
            <label htmlFor={confirmId} style={styles.label}>
              Confirm new password
            </label>
            <input
              id={confirmId}
              ref={confirmRef}
              className="field"
              style={styles.input}
              name="confirm_new_password"
              type="password"
              autoComplete="new-password"
              required
              value={confirm}
              onChange={(event) => {
                setConfirm(event.target.value);
                revalidate(current, next, event.target.value);
              }}
              aria-invalid={errors.confirm ? true : undefined}
              aria-describedby={describedBy(errors.confirm, confirmErrorId)}
              readOnly={pending || signingOut}
            />
            {errors.confirm ? (
              <span id={confirmErrorId} style={styles.fieldError}>
                {errors.confirm}
              </span>
            ) : null}
          </div>

          {/* `aria-disabled`, never `disabled`: this is the control the visitor
              pressed, and disabling a focused element blurs it — the keyboard
              would sit on `<body>` for as long as the POST takes (up to the
              15 s deadline) with nothing announced and nothing to press. It
              stays mounted and focused, announced as unavailable, and
              `handleSubmit` is what refuses the second press. The same answer
              `components/w3/primitives.tsx` gives for Retry; `.action[aria-
              disabled="true"]` already carries the `[disabled]` look. */}
          <button
            type="submit"
            className="action"
            style={styles.submit}
            aria-disabled={pending || signingOut || undefined}
            aria-busy={pending}
          >
            {pending ? "Changing password…" : "Change password"}
          </button>
        </form>

        {/* Reachable while the change-password POST is in flight: it is the one
            way out of a screen whose request may never answer, and the provider
            gives that POST up so the sign-out does not queue behind it. */}
        <button
          type="button"
          className="action action--quiet"
          onClick={() => void handleSignOut()}
          disabled={signingOut}
        >
          {signingOut ? "Signing out…" : "Sign out"}
        </button>

        <p style={styles.note}>
          Changing your password signs you out everywhere: Sigma ends every session on
          your account, so you will sign in again with the new one.
        </p>
      </div>
    </main>
  );
}

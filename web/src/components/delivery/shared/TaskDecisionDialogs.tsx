/**
 * Accept and Reopen, shared by the board and the Reviews queue.
 *
 * Both decisions write to the same two routes with the same headers, and both
 * are reachable from two screens, so the dialog — not just its copy — is shared.
 * The caller owns the write hook: it knows which object's `version` the route
 * guards and which reads the write invalidates.
 */
import { useEffect, useId, useRef, useState } from "react";

import { Dialog } from "./Dialog";
import { deliveryMessage, type DeliveryMessage } from "./errors";
import { useReseedWhenRecordChanges } from "./useRecordChange";

/** `delivery/tasks.py` caps the reopen reason at 2,000 characters. */
export const REOPEN_REASON_MAX = 2000;
/** `NoteBody.note` is `Field(default="", max_length=2000)` — the same ceiling. */
export const ACCEPT_NOTE_MAX = 2000;

export interface DecisionDialogProps {
  open: boolean;
  /** What is being decided on, shown so nobody acts on the wrong row. */
  taskTitle: string;
  onClose: () => void;
  /** Resolves true when the write succeeded; the dialog closes on true. */
  onConfirm: (text: string) => Promise<boolean>;
  pending: boolean;
  error: unknown;
  /**
   * Re-sends the same request with the same key, for an unknown outcome.
   *
   * It resolves like `onConfirm`: true when the retry succeeded, so the dialog
   * closes on it. A retry that silently left the dialog open with its confirm
   * button live was an invitation to press again — and a second press is a new
   * intent with a new key, which the server has no receipt for.
   */
  onRetry?: () => Promise<boolean> | void;
  /**
   * The row this dialog is a decision **on**.
   *
   * These dialogs are mounted for the life of their screen — `Dialog` returns
   * `null` when closed, so only its contents come and go — and both screens that
   * render them are one mounted component per route pattern. The caller's write
   * hook drops its own error when the row changes, but the message held through
   * a retry below is this component's state and no caller can reach it: a Try
   * again in flight on task 301 carried 301's sentence into 302's dialog.
   *
   * The **note being typed** is the same state at the other end of the dialog,
   * and it was cleared only when `open` changed. On the task record `open` does
   * not change across a walk from 301 to 302 — the flag behind it is kept there
   * on purpose (`w6-identity-review1` finding 2) and the new record offers the
   * same decision — so a reason written about 301 was still in the textarea when
   * Reopen was pressed on 302, and it went into 302's history. See
   * `useReseedWhenRecordChanges`.
   */
  identity?: string;
}

/**
 * The retry, wired to finish the intent it re-sends: a retry that succeeds is
 * the same outcome as a confirm that succeeded, so it closes the dialog.
 */
function retryThenClose(
  onRetry: DecisionDialogProps["onRetry"],
  onClose: () => void,
): (() => Promise<void>) | undefined {
  if (!onRetry) return undefined;
  return () =>
    Promise.resolve(onRetry()).then((done) => {
      if (done === true) onClose();
    });
}

function WriteProblem({
  error,
  onRetry,
  inlineField,
  identity,
}: {
  error: unknown;
  onRetry?: () => Promise<void>;
  /** The row this message is about — see `DecisionDialogProps.identity`. */
  identity?: string;
  /**
   * The one body field this dialog renders a control for (`note` / `reason`).
   *
   * A 422 names its fields, and the dialog shows that one against its own
   * textarea — so it is listed here rather than twice. Every *other* field the
   * server named is still printed below, because a message parsed and then
   * dropped is a refusal the person cannot act on: before this, the whole
   * `fields` map was discarded and the dialog said only "could not be saved".
   */
  inlineField?: string;
}) {
  const detail = deliveryMessage(error);
  /**
   * The retry this problem block started.
   *
   * Pressing Try again clears the write's error, which empties this block — and
   * the element deleted is the one the keyboard is on, which drops focus to
   * `<body>`, outside the dialog's own trap, mid-decision. So the message is
   * held while its own retry runs and the button stays mounted, focusable and
   * `aria-disabled`, with the handler refusing the repeat.
   */
  const [retrying, setRetrying] = useState(false);
  /**
   * The message and the callback that produced it, held as one pair.
   *
   * `onRetry` is derived from the live row and its live authority — the caller
   * hands `undefined`, or a handler that refuses, the moment the server stops
   * offering the decision. That can happen while this very retry is in flight,
   * and the element the keyboard is on is the button it would unmount. So the
   * request keeps running the callback it was started with.
   */
  const held = useRef<{ detail: DeliveryMessage; retry?: () => Promise<void> } | null>(null);
  /* Which retry `retrying` is about: raised per press, lowered only by the press
     that raised it, so a retry started on the row before this one cannot clear
     a flag that is not its own. */
  const run = useRef(0);
  /* The pair is dropped during the render that first sees a new row — React's
     documented "adjust state while rendering", never an effect. The request
     already out still settles; it simply has nowhere left to report. */
  const [shownFor, setShownFor] = useState(identity);
  if (shownFor !== identity) {
    setShownFor(identity);
    held.current = null;
    run.current += 1;
    setRetrying(false);
  }
  if (detail) held.current = { detail, retry: onRetry };
  const shown = detail ?? (retrying ? held.current?.detail ?? null : null);
  const retry = detail ? onRetry : retrying ? held.current?.retry : undefined;

  const again = () => {
    if (retrying || !retry) return;
    const mine = (run.current += 1);
    setRetrying(true);
    void retry().finally(() => {
      if (run.current === mine) setRetrying(false);
    });
  };

  // Always mounted, contents conditional: a `role="alert"` that appears with its
  // text is not reliably announced, and one that leaves the tree takes its own
  // announcement with it.
  return (
    <div className="delivery-dialog__problem" role="alert">
      {shown ? (
        <>
          <p className="delivery-dialog__problem-text">{shown.message}</p>
          {shown.hint ? <p className="support">{shown.hint}</p> : null}
          {Object.entries(shown.fields).filter(([field]) => field !== inlineField).length > 0 ? (
            <ul className="delivery-dialog__problem-fields">
              {Object.entries(shown.fields)
                .filter(([field]) => field !== inlineField)
                .map(([field, text]) => (
                  <li className="support" key={field}>{field}: {text}</li>
                ))}
            </ul>
          ) : null}
          {shown.retryable && (retry || retrying) ? (
            <button
              type="button"
              className="action action--quiet"
              aria-disabled={retrying ? true : undefined}
              onClick={again}
            >
              Try again
            </button>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/**
 * Accept. The note is optional (`NoteBody.note` defaults to `""`), so the
 * dialog never blocks on it.
 */
export function AcceptDialog({ open, taskTitle, onClose, onConfirm, pending, error, onRetry, identity }: DecisionDialogProps) {
  const [note, setNote] = useState("");
  const noteId = useId();
  const capId = useId();
  const errorId = useId();
  useEffect(() => { if (open) setNote(""); }, [open]);
  /* And when the row changes under an open dialog, which `open` does not see —
     see `DecisionDialogProps.identity`. A render-phase re-seed rather than a
     second effect: an effect would commit 301's note against 302 for a frame,
     and a press in that frame is the defect. */
  useReseedWhenRecordChanges(identity ?? "", () => setNote(""));
  /** The server's own message for this field, when a 422 named it. */
  const noteError = deliveryMessage(error)?.fields.note;

  return (
    <Dialog
      open={open}
      busy={pending}
      title="Accept this work"
      description={`Accepting “${taskTitle}” records the decision in the project's history.`}
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={pending ? true : undefined}
            onClick={() => { if (!pending) onClose(); }}
          >
            Cancel
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={pending ? true : undefined}
            onClick={() => {
              // The control keeps focus while pending, so the refusal is here.
              if (pending) return;
              void onConfirm(note).then((done) => { if (done) onClose(); });
            }}
          >
            {pending ? "Accepting…" : "Accept"}
          </button>
        </>
      }
    >
      <label className="field-label" htmlFor={noteId}>Note (optional)</label>
      {/* `maxLength` is the server's own ceiling, so 2,001 characters cannot be
          typed into a request the route would refuse. The cap is stated beside
          the field rather than enforced silently. */}
      <textarea
        id={noteId}
        className="field"
        rows={3}
        maxLength={ACCEPT_NOTE_MAX}
        value={note}
        readOnly={pending}
        aria-describedby={[capId, noteError ? errorId : null].filter(Boolean).join(" ")}
        aria-invalid={noteError ? true : undefined}
        onChange={(event) => setNote(event.target.value)}
      />
      <p className="support" id={capId}>
        {note.length} of {ACCEPT_NOTE_MAX} characters.
      </p>
      {noteError ? <p className="d-field__error" id={errorId}>{noteError}</p> : null}
      <WriteProblem error={error} onRetry={retryThenClose(onRetry, onClose)} inlineField="note" identity={identity} />
    </Dialog>
  );
}

/**
 * Reopen. The reason is required (`ReasonBody.reason`) and capped at 2,000
 * characters; the count is shown rather than the field silently truncating.
 */
export function ReopenDialog({ open, taskTitle, onClose, onConfirm, pending, error, onRetry, identity }: DecisionDialogProps) {
  const [reason, setReason] = useState("");
  const reasonId = useId();
  const countId = useId();
  const errorId = useId();
  useEffect(() => { if (open) setReason(""); }, [open]);
  /* And when the row changes under an open dialog — see `AcceptDialog`. */
  useReseedWhenRecordChanges(identity ?? "", () => setReason(""));
  /** The server's own message for this field, when a 422 named it. */
  const reasonError = deliveryMessage(error)?.fields.reason;

  const tooLong = reason.length > REOPEN_REASON_MAX;
  const empty = reason.trim().length === 0;

  return (
    <Dialog
      open={open}
      busy={pending}
      title="Reopen this work"
      description={`Reopening “${taskTitle}” puts it back into progress and records the reason.`}
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className="action action--quiet"
            aria-disabled={pending ? true : undefined}
            onClick={() => { if (!pending) onClose(); }}
          >
            Cancel
          </button>
          <button
            type="button"
            className="action"
            aria-disabled={pending || empty || tooLong ? true : undefined}
            onClick={() => {
              if (pending || empty || tooLong) return;
              void onConfirm(reason).then((done) => { if (done) onClose(); });
            }}
          >
            {pending ? "Reopening…" : "Reopen"}
          </button>
        </>
      }
    >
      <label className="field-label" htmlFor={reasonId}>Reason</label>
      <textarea
        id={reasonId}
        className="field"
        rows={4}
        value={reason}
        readOnly={pending}
        aria-describedby={[countId, reasonError ? errorId : null].filter(Boolean).join(" ")}
        aria-invalid={tooLong || reasonError ? true : undefined}
        onChange={(event) => setReason(event.target.value)}
      />
      <p className="support" id={countId}>
        {tooLong
          ? `${reason.length} of ${REOPEN_REASON_MAX} characters — too long to save.`
          : `${reason.length} of ${REOPEN_REASON_MAX} characters.`}
      </p>
      {reasonError ? <p className="d-field__error" id={errorId}>{reasonError}</p> : null}
      <WriteProblem error={error} onRetry={retryThenClose(onRetry, onClose)} inlineField="reason" identity={identity} />
    </Dialog>
  );
}

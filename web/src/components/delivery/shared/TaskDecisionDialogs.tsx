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

/** `delivery/tasks.py` caps the reopen reason at 2,000 characters. */
export const REOPEN_REASON_MAX = 2000;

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

function WriteProblem({ error, onRetry }: { error: unknown; onRetry?: () => Promise<void> }) {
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
  if (detail) held.current = { detail, retry: onRetry };
  const shown = detail ?? (retrying ? held.current?.detail ?? null : null);
  const retry = detail ? onRetry : retrying ? held.current?.retry : undefined;

  const again = () => {
    if (retrying || !retry) return;
    setRetrying(true);
    void retry().finally(() => setRetrying(false));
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
export function AcceptDialog({ open, taskTitle, onClose, onConfirm, pending, error, onRetry }: DecisionDialogProps) {
  const [note, setNote] = useState("");
  const noteId = useId();
  useEffect(() => { if (open) setNote(""); }, [open]);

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
      <textarea
        id={noteId}
        className="field"
        rows={3}
        value={note}
        readOnly={pending}
        onChange={(event) => setNote(event.target.value)}
      />
      <WriteProblem error={error} onRetry={retryThenClose(onRetry, onClose)} />
    </Dialog>
  );
}

/**
 * Reopen. The reason is required (`ReasonBody.reason`) and capped at 2,000
 * characters; the count is shown rather than the field silently truncating.
 */
export function ReopenDialog({ open, taskTitle, onClose, onConfirm, pending, error, onRetry }: DecisionDialogProps) {
  const [reason, setReason] = useState("");
  const reasonId = useId();
  const countId = useId();
  useEffect(() => { if (open) setReason(""); }, [open]);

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
        aria-describedby={countId}
        aria-invalid={tooLong ? true : undefined}
        onChange={(event) => setReason(event.target.value)}
      />
      <p className="support" id={countId}>
        {tooLong
          ? `${reason.length} of ${REOPEN_REASON_MAX} characters — too long to save.`
          : `${reason.length} of ${REOPEN_REASON_MAX} characters.`}
      </p>
      <WriteProblem error={error} onRetry={retryThenClose(onRetry, onClose)} />
    </Dialog>
  );
}

/**
 * One authorized binary read — a revision download (plan §5.7) or a ZIP export
 * (§8) — with the same discipline the write hook keeps.
 *
 * These are **reads**, so there is no `If-Match`, no `Idempotency-Key` and no
 * cache to invalidate: nothing on the server moves. What they share with a write
 * is everything else, and each of those pieces is here because the write hook
 * paid for it already:
 *
 * - **Server authority, re-read as the request goes out.** The control is drawn
 *   from `allowed_actions`, and a refetch between the draw and the press is
 *   exactly where `EXPORT_TOO_LARGE` or `EXPORT_EMPTY` arrives, so the press
 *   asks again rather than trusting the render it came from.
 * - **The compact shell sends nothing it renders no control for.** Export is
 *   hidden on mobile (§5.8, D10) while a single-revision download is not, so
 *   each call says for itself whether it is blocked; the handler refuses rather
 *   than relying on the button being absent.
 * - **One request at a time, and a retry is the same request.** The subject —
 *   which revision, which archive — travels with the job, so a notice offering
 *   Try again cannot re-send a different one than the message is about.
 * - **A refusal is a refusal.** A 401, the password-change 403 and the generic
 *   403/404 reach `useDeliveryRefusal`, the handling every other delivery call
 *   shares: the session is reconciled and this project's records are buried.
 *   Holding the message alone left records the server had just refused on
 *   screen behind the error.
 *
 * **Only the subject is held.** The call, the server action behind it and "does
 * the compact shell render a control for this at all" are resolved from the
 * screen's *current* render on every press, through `resolve`. Holding the
 * request object instead meant a failed desktop export could still be re-sent
 * after the window narrowed past 860 px, where §5.8/D10 renders no export
 * control — and a refetch that withdrew the action was never seen.
 *
 * Nothing is cached: the bytes go straight to the browser's save flow and are
 * never held, which is also why a failure here leaves no stale state behind.
 */
import { useCallback, useRef, useState } from "react";

import { ApiError } from "../../../lib/api";
import { isActionLive, useDeliveryRefusal } from "../../../lib/deliveryApi";
import type { ActionLike } from "../../../lib/deliveryApi";
import { saveBlob } from "../../../lib/documentsApi";
import type { Attachment } from "../../../lib/documentsApi";

/**
 * What a subject means *right now* — rebuilt by the screen on every render, so
 * a retry reads the live record, the live action and the live viewport.
 */
export interface AttachmentTarget {
  /** Perform the read. */
  fetch: () => Promise<Attachment>;
  /** The server action behind the control, re-read as the request goes out. */
  authority: () => ActionLike | undefined | null;
  /** This control is not rendered on the compact shell (export, §5.8). */
  blocked?: boolean;
}

/**
 * Resolve a subject against the current render. `null` means the screen draws
 * no control for it any more — a row that left the list, a revision that is no
 * longer on this page — which is refused exactly like a withdrawn action.
 */
export type AttachmentResolve = (subject: string) => AttachmentTarget | null;

export interface AttachmentState {
  /** The subject currently being fetched, or `null`. */
  pendingSubject: string | null;
  pending: boolean;
  error: ApiError | null;
  /** The subject the error is about — so the message sits on the right row. */
  errorSubject: string | null;
  start: (subject: string) => Promise<void>;
  /** Re-send the held subject. Refused on what `start` is refused on, now. */
  retry: () => Promise<void>;
  /** Is there a held subject, and would it still be allowed out? */
  canRetry: boolean;
  reset: () => void;
}

export function useAttachment(projectId: number, resolve: AttachmentResolve): AttachmentState {
  const [pendingSubject, setPendingSubject] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [errorSubject, setErrorSubject] = useState<string | null>(null);
  const held = useRef<string | null>(null);
  // Both of these are read inside the handler, which runs long after the render
  // it was pressed in: a ref assigned every render is how the request sees the
  // *current* screen rather than the one the button was drawn in.
  const resolveRef = useRef(resolve);
  resolveRef.current = resolve;
  const refusal = useDeliveryRefusal();
  const refusalRef = useRef(refusal);
  refusalRef.current = refusal;
  // The pending flag is read inside the handler as well as rendered, so it is a
  // ref too: a control that keeps focus while pending stays clickable on
  // purpose (`aria-disabled`, never `disabled`), and the refusal lives here.
  const busy = useRef(false);

  const perform = useCallback(
    async (subject: string) => {
      if (busy.current) return;
      const target = resolveRef.current(subject);
      const stop =
        target === null
          ? new ApiError("This download is no longer available to you.", { status: 0, code: "action_withdrawn" })
          : target.blocked
            ? new ApiError("This screen is read-only on a small screen.", { status: 0, code: "read_only_surface" })
            : !isActionLive(target.authority())
              ? new ApiError("This download is no longer available to you.", { status: 0, code: "action_withdrawn" })
              : null;
      if (stop || target === null) {
        held.current = subject;
        setError(stop);
        setErrorSubject(subject);
        return;
      }
      busy.current = true;
      held.current = subject;
      setPendingSubject(subject);
      setError(null);
      setErrorSubject(null);
      try {
        const attachment = await target.fetch();
        // The one side effect: the browser's own save flow, from a blob this app
        // never keeps. No cache is written, so nothing here can go stale.
        saveBlob(attachment.blob, attachment.filename);
      } catch (cause) {
        // Before the message: a refused binary read is a refusal of this
        // project's records, exactly as a refused list read is.
        refusalRef.current(cause, projectId);
        setError(
          cause instanceof ApiError
            ? cause
            : new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" }),
        );
        setErrorSubject(subject);
      } finally {
        busy.current = false;
        setPendingSubject(null);
      }
    },
    [projectId],
  );

  const retry = useCallback(async () => {
    const subject = held.current;
    if (subject === null) return;
    await perform(subject);
  }, [perform]);

  const reset = useCallback(() => {
    held.current = null;
    setError(null);
    setErrorSubject(null);
  }, []);

  /**
   * Whether Try again is offered is decided in *this* render, from the subject
   * the message is about — so a refetch that withdrew the action, or a window
   * narrowed past 860 px, takes the control away without a press.
   */
  const retryTarget = errorSubject === null ? null : resolve(errorSubject);
  const canRetry =
    retryTarget !== null && !retryTarget.blocked && isActionLive(retryTarget.authority());

  return {
    pendingSubject,
    pending: pendingSubject !== null,
    error,
    errorSubject,
    start: perform,
    retry,
    canRetry,
    reset,
  };
}

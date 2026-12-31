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
 * - **A refusal is a refusal, classified like every other read's.** A 401, the
 *   password-change 403 and the generic 403/404 reach `useDeliveryRefusal`, the
 *   handling every other delivery call shares — and they reach it carrying this
 *   read's own key (`scope.read`), so `burialOf` answers for a download exactly
 *   as it answers for a cached read. A download is an **auxiliary** read: it
 *   buries its own family, which is no cache entry at all, and the screen it was
 *   pressed on stays standing. Handing it the project instead was the burial a
 *   refused *record* read gets, and a single revision answering 404 then took
 *   the document record and its revision history down with it while
 *   `GET /documents/{id}` beside it answered 200. For the 401 and the
 *   password-change 403 only, the session is reconciled or the account is sent
 *   to the change-password screen — neither is scoped by the read, because
 *   both are about the session wherever the person is standing.
 *
 * **Only the subject is held.** The call, the server action behind it and "does
 * the compact shell render a control for this at all" are resolved from the
 * screen's *current* render on every press, through `resolve`. Holding the
 * request object instead meant a failed desktop export could still be re-sent
 * after the window narrowed past 860 px, where §5.8/D10 renders no export
 * control — and a refetch that withdrew the action was never seen.
 *
 * **An answer belongs to the screen that asked.** `reset()` opens a new
 * generation — a new project, a new record, a surface that says this state is
 * about nothing it is showing. Nothing aborts a binary read, so the request
 * keeps running and its bytes still reach the save flow somebody asked for, but
 * its *answer* must not land on the surface that replaced it: document A's
 * export answering 503 after a navigation published "Try again" on document B,
 * where the held subject had already been cleared, so the retry had nothing to
 * re-send. The refusal handling still runs — a 401 and the password-change 403
 * are about the session wherever the person stands, and the generic 403/404
 * is about the read this request was, neither of which stops being true because
 * the screen moved on — and only the displayed state is dropped.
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
  /**
   * The cache key naming this read, from `deliveryKeys` — `revisionContent`,
   * `documentExport`, `projectExport`.
   *
   * Required, so a download added later cannot forget it: the key is what
   * *classifies* the refusal. These reads hold no cache entry at all (the bytes
   * go straight to the browser's save flow and are never held), and the
   * classification is what says so — an auxiliary read buries its own family
   * and nothing else, where this hook used to hand every refusal the project
   * burial a refused *record* read gets, so one revision's 404 buried the
   * document record and its history that `GET /documents/{id}` was still
   * answering 200 for.
   */
  readKey: readonly unknown[];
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
  /**
   * Does this surface draw a control for the held subject at all?
   *
   * `canRetry` answers "may this be re-sent"; a notice needs the other half,
   * because §5.8/D10 asks for **absence from the DOM**, not a refused press.
   * It is read off the *held* subject rather than the error's, since the held
   * one outlives the error while the notice's own retry is in flight — which is
   * the window where narrowing past 860 px left a pending export's Try again
   * keyboard-reachable on a shell that renders no export control.
   *
   * It answers for the **live authority** as well as for the viewport, and for
   * the same reason: every control on this tab is drawn from `allowed_actions`
   * and nothing else (§5.2, §6), so a refetch that withdraws `document.export`
   * has to take the retry out of the DOM, not merely refuse the press. During
   * that one window the error is cleared, so `canRetry` — which reads the
   * error's subject — has nothing to speak for, and the withdrawn export's Try
   * again stayed keyboard-focusable next to an Export control the same refetch
   * had already removed.
   */
  retryBlocked: boolean;
  reset: () => void;
}

export function useAttachment(projectId: number, resolve: AttachmentResolve): AttachmentState {
  const [pendingSubject, setPendingSubject] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [errorSubject, setErrorSubject] = useState<string | null>(null);
  /**
   * The subject this notice is about, held until `reset`.
   *
   * State rather than a ref because the *render* needs it: a retry clears the
   * error it is re-sending, so `errorSubject` is null for the length of the
   * request and only this can say which control the held message belongs to.
   */
  const [held, setHeld] = useState<string | null>(null);
  // These are read inside the handler, which runs long after the render it was
  // pressed in: a ref assigned every render is how the request sees the
  // *current* screen rather than the one the button was drawn in.
  const heldRef = useRef(held);
  heldRef.current = held;
  const resolveRef = useRef(resolve);
  resolveRef.current = resolve;
  const refusal = useDeliveryRefusal();
  const refusalRef = useRef(refusal);
  refusalRef.current = refusal;
  /**
   * Which generation owns this state, and which one owns the request in flight.
   *
   * `busy` is the one-at-a-time guard — a control that keeps focus while
   * pending stays clickable on purpose (`aria-disabled`, never `disabled`), so
   * the handler is what refuses the repeat. It holds the *generation* rather
   * than a boolean: a read left running by a screen this one replaced must not
   * silently refuse the new screen's first press, and when it settles it may
   * only clear a flag it still owns.
   */
  const generation = useRef(0);
  const busy = useRef<number | null>(null);

  const perform = useCallback(
    async (subject: string) => {
      const gen = generation.current;
      if (busy.current === gen) return;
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
        setHeld(subject);
        setError(stop);
        setErrorSubject(subject);
        return;
      }
      busy.current = gen;
      setHeld(subject);
      setPendingSubject(subject);
      setError(null);
      setErrorSubject(null);
      try {
        const attachment = await target.fetch();
        // The one side effect: the browser's own save flow, from a blob this app
        // never keeps. No cache is written, so nothing here can go stale.
        saveBlob(attachment.blob, attachment.filename);
      } catch (cause) {
        // Before the message: a refused binary read is classified exactly as a
        // refused cached read is, by its own key (`burialOf`). A download is an
        // *auxiliary* read, so it buries its own family — which is no cache
        // entry, since nothing here is cached — and the screen stays standing:
        // `GET /documents/{id}` answering 200 beside a revision-content 404 is
        // the server refusing the bytes of one revision and nothing else.
        // Passing the project instead was the record-read burial, and it
        // replaced a document the server was still serving with the not-found.
        //
        // It runs for an obsolete generation too: the session branches a 401
        // and the password-change 403 take do not stop being true because the
        // screen moved on.
        refusalRef.current(cause, projectId, { read: target.readKey });
        // The message, though, is this screen's: a completion that belongs to
        // the surface this one replaced publishes nothing, or it would offer a
        // Try again for a subject that is no longer held.
        if (generation.current !== gen) return;
        setError(
          cause instanceof ApiError
            ? cause
            : new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" }),
        );
        setErrorSubject(subject);
      } finally {
        if (busy.current === gen) busy.current = null;
        if (generation.current === gen) setPendingSubject(null);
      }
    },
    [projectId],
  );

  const retry = useCallback(async () => {
    const subject = heldRef.current;
    if (subject === null) return;
    await perform(subject);
  }, [perform]);

  const reset = useCallback(() => {
    // Everything still in flight belongs to the screen this one replaced.
    generation.current += 1;
    setHeld(null);
    setError(null);
    setErrorSubject(null);
    setPendingSubject(null);
  }, []);

  /**
   * Whether Try again is offered is decided in *this* render, from the subject
   * the message is about — so a refetch that withdrew the action, or a window
   * narrowed past 860 px, takes the control away without a press.
   */
  const retryTarget = errorSubject === null ? null : resolve(errorSubject);
  const canRetry =
    retryTarget !== null && !retryTarget.blocked && isActionLive(retryTarget.authority());
  /* The same question for the *held* subject, which the notice keeps through
     its own retry — the live viewport and the live authority both, since a
     control drawn from an action the server has taken back is a control this
     screen may not draw at all. A subject the screen no longer resolves counts
     as blocked: there is no control for it either way. */
  const heldTarget = held === null ? null : resolve(held);
  const retryBlocked =
    held !== null &&
    (heldTarget === null || heldTarget.blocked === true || !isActionLive(heldTarget.authority()));

  return {
    pendingSubject,
    pending: pendingSubject !== null,
    error,
    errorSubject,
    start: perform,
    retry,
    canRetry,
    retryBlocked,
    reset,
  };
}

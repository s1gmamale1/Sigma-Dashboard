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
 *
 * Nothing is cached: the bytes go straight to the browser's save flow and are
 * never held, which is also why a failure here leaves no stale state behind.
 */
import { useCallback, useRef, useState } from "react";

import { ApiError } from "../../../lib/api";
import { isActionLive } from "../../../lib/deliveryApi";
import type { ActionLike } from "../../../lib/deliveryApi";
import { saveBlob } from "../../../lib/documentsApi";
import type { Attachment } from "../../../lib/documentsApi";

export interface AttachmentRequest {
  /**
   * What this download is about, in a form the screen can compare: a revision's
   * id, `export:document`, `export:project`. It is what a per-row spinner is
   * keyed on and what a held retry re-sends.
   */
  subject: string;
  /** Perform the read. Called again, unchanged, by `retry`. */
  fetch: () => Promise<Attachment>;
  /** The server action behind the control, re-read as the request goes out. */
  authority: () => ActionLike | undefined | null;
  /** This control is not rendered on the compact shell (export, §5.8). */
  blocked?: boolean;
}

export interface AttachmentState {
  /** The subject currently being fetched, or `null`. */
  pendingSubject: string | null;
  pending: boolean;
  error: ApiError | null;
  /** The subject the error is about — so the message sits on the right row. */
  errorSubject: string | null;
  start: (request: AttachmentRequest) => Promise<void>;
  /** Re-send the held request. Refused on what `start` is refused on, now. */
  retry: () => Promise<void>;
  /** Is there a held request, and would it still be allowed out? */
  canRetry: boolean;
  reset: () => void;
}

export function useAttachment(): AttachmentState {
  const [pendingSubject, setPendingSubject] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [errorSubject, setErrorSubject] = useState<string | null>(null);
  const held = useRef<AttachmentRequest | null>(null);
  // The pending flag is read inside the handler as well as rendered, so it is a
  // ref too: a control that keeps focus while pending stays clickable on
  // purpose (`aria-disabled`, never `disabled`), and the refusal lives here.
  const busy = useRef(false);
  // Read during render for `canRetry`; see `useDeliveryWrite`, where the same
  // reasoning applies — it is written in the same tick as the state change that
  // caused the render, so it is never a frame behind.
  const [, bump] = useState(0);

  const perform = useCallback(async (request: AttachmentRequest) => {
    if (busy.current) return;
    const stop = request.blocked
      ? new ApiError("This screen is read-only on a small screen.", { status: 0, code: "read_only_surface" })
      : !isActionLive(request.authority())
        ? new ApiError("This download is no longer available to you.", { status: 0, code: "action_withdrawn" })
        : null;
    if (stop) {
      held.current = request;
      setError(stop);
      setErrorSubject(request.subject);
      return;
    }
    busy.current = true;
    held.current = request;
    setPendingSubject(request.subject);
    setError(null);
    setErrorSubject(null);
    try {
      const attachment = await request.fetch();
      // The one side effect: the browser's own save flow, from a blob this app
      // never keeps. No cache is written, so nothing here can go stale.
      saveBlob(attachment.blob, attachment.filename);
    } catch (cause) {
      setError(
        cause instanceof ApiError
          ? cause
          : new ApiError("Could not reach the Sigma API.", { status: 0, code: "network_error" }),
      );
      setErrorSubject(request.subject);
    } finally {
      busy.current = false;
      setPendingSubject(null);
      bump((count) => count + 1);
    }
  }, []);

  const retry = useCallback(async () => {
    const request = held.current;
    if (!request) return;
    await perform(request);
  }, [perform]);

  const reset = useCallback(() => {
    held.current = null;
    setError(null);
    setErrorSubject(null);
  }, []);

  const request = held.current;
  const canRetry =
    request !== null && !request.blocked && isActionLive(request.authority());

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

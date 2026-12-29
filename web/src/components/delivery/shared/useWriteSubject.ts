/**
 * Which of a panel's several writes its one shared notice is about.
 *
 * A screen-level notice sits under a table or a card list and serves two or
 * three writes at once — update and remove, upload and delete, close and delete.
 * Every one of those panels picked which write to show by asking which one was
 * *carrying* an error:
 *
 * ```
 * error={patch.error ?? remove.error}
 * onRetry={patch.error ? patch.retry : remove.retry}
 * ```
 *
 * That expression is wrong twice over. It reads the thing a retry **clears**, so
 * one render into a retry the answer is the other write's callback (an icon
 * upload's Try again became the icon's delete) or `undefined`, which deletes the
 * button the keyboard is on. And where both writes are holding an error it shows
 * the *first* one regardless of which press the person is waiting on: fail a
 * role change for member 31, then fail a removal of member 32, press the one
 * Try again — and member **31** is patched again. The sentence on screen was 31's
 * all along, and nothing on it says so.
 *
 * The subject is therefore **recorded when the press is made**, not derived
 * afterwards, and the notice draws both its message and its retry from that one
 * write. The identity string it also yields goes to `WriteNotice`, whose held
 * message-and-callback pair is its own state and survives a subject change
 * otherwise.
 *
 * This is deliberately *not* a guess the notice could make for itself: only the
 * handler knows which write it is about to start.
 */
import { useState } from "react";

import type { ApiError } from "../../../lib/api";

/** As much of a `DeliveryWrite` as a shared notice reads. */
export interface SubjectWrite {
  error: ApiError | null;
  /** Would a re-send be allowed to go out — the live authority, per render. */
  canRetry: boolean;
  retry: () => void | Promise<unknown>;
}

/** What a shared `WriteNotice` is handed. */
export interface SubjectNotice {
  error: ApiError | null;
  onRetry: (() => void | Promise<unknown>) | undefined;
  /** `record:subject`, so the notice drops a held pair that is not this one's. */
  identity: string;
}

export interface WriteSubject<K extends string> {
  /** The subject as the last press recorded it. */
  subject: K | null;
  /** Record it. Call this in the handler, immediately before `submit()`. */
  start: (subject: K) => void;
  /**
   * What the shared notice draws: this subject's own message and its own retry,
   * gated on its own live authority.
   *
   * `record` is whatever the screen is a screen *of* — the project id, usually —
   * so that a walk to a cached sibling drops a held pair too. The hook's own
   * `identity` option closes the generation; this closes the notice's half.
   */
  notice: (writes: Record<K, SubjectWrite>, record: string | number) => SubjectNotice;
}

export function useWriteSubject<K extends string>(): WriteSubject<K> {
  const [subject, setSubject] = useState<K | null>(null);
  return {
    subject,
    start: setSubject,
    notice: (writes, record) => {
      const write = subject === null ? null : writes[subject];
      return {
        error: write?.error ?? null,
        // The same authority the launching control is drawn from, re-read every
        // render: a refetch that withdraws the action takes this button too.
        onRetry: write && write.canRetry ? write.retry : undefined,
        identity: `${record}:${subject ?? "none"}`,
      };
    },
  };
}

/**
 * Every state the documents API can answer with, in words.
 *
 * Plan §11 is the single source of the exact numbers and the exact codes, and
 * §12.3 holds this tab to **43 forceable states** — its 33 rows, minus row 27,
 * plus row 27's 11 `DOCUMENT_REJECTED` reasons. The table below has one entry
 * per state, and `documentMessage` resolves any refusal to exactly one of them,
 * because the failure §12.3 exists to prevent is an unexplained blank panel.
 *
 * Three rules the copy follows:
 *
 * - **It names the limit or the rule, never a measurement of the payload.**
 *   §11 guarantees `details` carries the breached limit and nothing about the
 *   file, so the numbers quoted here are the server's own — and where a number
 *   is absent the sentence states the rule without one rather than inventing it.
 * - **The generic 404 says the same thing for "no access" and for "no such
 *   document"** (§1.2). One sentence, one hint, no branch — a difference in copy
 *   would be the disclosure the status code is careful not to make.
 * - **It never claims a change landed or did not** unless the status says so. A
 *   refusal the server answered changed nothing; a deadline or a 5xx left the
 *   outcome unknown, which is what `retryable` and the shared "retrying is safe"
 *   hint are for.
 */
import { ApiError } from "../../../lib/api";
import { fieldErrors, wasNotSent } from "../../../lib/deliveryApi";
import {
  detailNumber,
  detailText,
  documentErrorCode,
  documentRejectedReason,
} from "../../../lib/documentsApi";
import type { DocumentErrorCode, DocumentRejectedReason } from "../../../lib/documentTypes";
import { deliveryMessage } from "../shared";
import type { DeliveryErrorKind, DeliveryMessage } from "../shared";

/** One state's copy. `detail` may quote one allowlisted number out of §11. */
interface Copy {
  kind: DeliveryErrorKind;
  message: string;
  hint: string | null;
  /** The reads behind this screen are now known to be stale. */
  refetch?: boolean;
  /** Re-sending the same intent under the same key is safe and useful. */
  retryable?: boolean;
  /** `error.details` key whose value the hint quotes, with `{n}` as its slot. */
  detail?: string;
}

const COUNT = "{n}";

/* -------------------------------------------------------------------------- */
/* §11 rows 1–32 and 23b, by `error.code`                                      */
/* -------------------------------------------------------------------------- */

const CODE_COPY: Partial<Record<DocumentErrorCode, Copy>> = {
  /* 1 — 400 */
  IF_MATCH_INVALID: {
    kind: "precondition",
    message: "This change named a version the server could not read, so nothing was saved.",
    hint: "The record has been reloaded. Try the change again.",
    refetch: true,
  },
  /* 2 — 400 */
  IDEMPOTENCY_KEY_REQUIRED: {
    kind: "precondition",
    message: "This change did not carry a request key, so nothing was saved.",
    hint: "Try the change again.",
  },
  /* 3 — 400 */
  IDEMPOTENCY_KEY_INVALID: {
    kind: "precondition",
    message: "The request key could not be read, so nothing was saved.",
    hint: `A request key may be at most ${COUNT} characters.`,
    detail: "max_length",
  },
  /* 8 — 403 */
  APPROVAL_REQUIRES_HUMAN_SESSION: {
    kind: "refused",
    message: "A decision on a revision has to come from a signed-in browser session.",
    hint: "Sign in in a browser and record the decision there — an API token cannot approve or reject.",
  },
  /* 10 — 408 */
  DOCUMENT_UPLOAD_TIMEOUT: {
    kind: "unknown",
    message: "The file did not finish uploading in time, so it is not known whether it was stored.",
    hint: "Retrying is safe — it will not store the file twice.",
    refetch: true,
    retryable: true,
  },
  /* 11 — 409 */
  DOCUMENT_ARCHIVED: {
    kind: "conflict",
    message: "This document is archived, so nothing was changed.",
    hint: "Unarchive it first — that is the only change an archived document accepts.",
    refetch: true,
  },
  /* 12 — 409 */
  DOCUMENT_NOT_ARCHIVED: {
    kind: "conflict",
    message: "This document is not archived, so there is nothing to unarchive.",
    hint: null,
    refetch: true,
  },
  /* 13 — 409 */
  DOCUMENT_REVISION_LIMIT_REACHED: {
    kind: "conflict",
    message: "This document has as many revisions as it can hold, so nothing was added.",
    hint: `A document keeps at most ${COUNT} revisions. Start a new document instead.`,
    detail: "max_revisions",
    refetch: true,
  },
  /* 14 — 409 */
  REVISION_NOT_LATEST: {
    kind: "conflict",
    message: "A decision can only be recorded on the latest revision, so nothing was saved.",
    hint: "A newer revision has landed. Decide on that one.",
    refetch: true,
  },
  /* 15 — 409 */
  REVISION_ALREADY_DECIDED: {
    kind: "conflict",
    message: "That revision already carries a decision, so nothing was saved.",
    hint: "A decision cannot be reversed. Upload a new revision and decide on that one.",
    refetch: true,
  },
  /* 16 — 409 */
  REVISION_ALREADY_LATEST: {
    kind: "conflict",
    message: "That revision is already the latest, so there is nothing to restore.",
    hint: null,
    refetch: true,
  },
  /* 17 — 409 */
  SELF_APPROVAL_FORBIDDEN: {
    kind: "conflict",
    message: "You cannot decide on a revision you uploaded yourself, so nothing was saved.",
    hint: "Ask another manager, or an admin, to record the decision.",
    refetch: true,
  },
  /* 18 — 409 */
  REVISION_SEQUENCE_CONFLICT: {
    kind: "conflict",
    message: "Another revision landed first, so nothing was added.",
    hint: "The history has been reloaded. Try the upload again.",
    refetch: true,
  },
  /* 19 — 409 */
  EXPORT_EMPTY: {
    kind: "conflict",
    message: "There is nothing here to export.",
    hint: null,
    refetch: true,
  },
  /* 20 — 409 */
  IDEMPOTENCY_KEY_REUSED: {
    kind: "conflict",
    message: "That request key was already used for a different change, so nothing was saved.",
    hint: "Start the change again.",
    refetch: true,
  },
  /* 21 — 409 */
  IDEMPOTENCY_IN_PROGRESS: {
    kind: "conflict",
    message: "The same change is still being saved.",
    hint: "Wait for it to finish, then reload the record.",
    refetch: true,
  },
  /* 22 — 412 */
  VERSION_CONFLICT: {
    kind: "stale",
    message: "This document changed while you were working on it, so nothing was saved.",
    hint: `The document is now at version ${COUNT}. The screen has been reloaded with it.`,
    detail: "current_version",
    refetch: true,
  },
  /* 23 — 413 */
  DOCUMENT_TOO_LARGE: {
    kind: "too_large",
    message: "That file is larger than this document type accepts, so nothing was uploaded.",
    hint: `The limit for the type you chose is ${COUNT} bytes.`,
    detail: "max_bytes",
  },
  /* 23b — 413 */
  REQUEST_TOO_LARGE: {
    kind: "too_large",
    message: "The whole upload was larger than the server accepts, so nothing was uploaded.",
    hint: `A single upload may be at most ${COUNT} bytes, file and form together.`,
    detail: "request_max_bytes",
  },
  /* 24 — 413 */
  DOCUMENT_REENCODE_TOO_LARGE: {
    kind: "too_large",
    message: "That image became too large when it was re-encoded as PNG, so nothing was stored.",
    hint: `A stored file may be at most ${COUNT} bytes. Save it smaller and upload it again.`,
    detail: "max_bytes",
  },
  /* 25 — 413 */
  EXPORT_TOO_LARGE: {
    kind: "too_large",
    message: "This export is larger than the server will assemble, so nothing was sent.",
    hint: `An export may cover at most ${COUNT} bytes. Export one document at a time instead.`,
    detail: "max_bytes",
  },
  /* 26 — 415 */
  DOCUMENT_TYPE_UNSUPPORTED: {
    kind: "validation",
    message: "That kind of file is not accepted here, so nothing was uploaded.",
    hint: null,
  },
  /* 28 — 422 */
  MULTIPART_INVALID: {
    kind: "validation",
    message: "The upload was not formed the way the server expects, so nothing was stored.",
    hint: "Choose the file again and retry.",
  },
  /* 29 — 422 */
  VALIDATION_ERROR: {
    kind: "validation",
    message: "Some of what was entered could not be saved.",
    hint: null,
  },
  /* 30 — 428 */
  IF_MATCH_REQUIRED: {
    kind: "precondition",
    message: "This change did not name the version it was replacing, so nothing was saved.",
    hint: "The record has been reloaded. Try the change again.",
    refetch: true,
  },
  /* 31 — 500 */
  INTERNAL_ERROR: {
    kind: "unknown",
    message: "Something went wrong on the server, so it is not known whether this change was saved.",
    hint: "Retrying is safe — it will not apply the change twice.",
    refetch: true,
    retryable: true,
  },
  /* 32 — 503 */
  WRITE_CONFLICT_RETRY: {
    kind: "conflict",
    message: "The document was busy, so nothing was saved.",
    hint: "Try again in a moment.",
    refetch: true,
    retryable: true,
  },
};

/* -------------------------------------------------------------------------- */
/* §11 row 27 — the 11 `DOCUMENT_REJECTED` reasons                             */
/* -------------------------------------------------------------------------- */

/**
 * Every reason is the *same* status and code (422 `DOCUMENT_REJECTED`); only
 * `details.reason` tells them apart, which is why they are 11 UI states and not
 * one. Each says what about the bytes was refused and, where the plan allows it,
 * which limit.
 */
const REJECTED_COPY: Record<DocumentRejectedReason, Copy> = {
  EMPTY_FILE: {
    kind: "validation",
    message: "That file is empty, so nothing was stored.",
    hint: "Choose a file with content in it.",
  },
  TYPE_MISMATCH: {
    kind: "validation",
    message: "The file's contents do not match the kind of file it was sent as, so nothing was stored.",
    hint: "Send it as the type it actually is.",
  },
  TEXT_NOT_UTF8: {
    kind: "validation",
    message: "That text file is not valid UTF-8, so nothing was stored.",
    hint: "Save it as UTF-8 and upload it again.",
  },
  TEXT_CONTAINS_NUL: {
    kind: "validation",
    message: "That text file contains a NUL byte, so nothing was stored.",
    hint: "Text files are stored byte for byte, and a NUL byte is not text.",
  },
  IMAGE_DECODE_FAILED: {
    kind: "validation",
    message: "That image could not be read, so nothing was stored.",
    hint: "Re-save it as a PNG, JPEG or WebP and upload it again.",
  },
  IMAGE_TOO_MANY_PIXELS: {
    kind: "validation",
    message: "That image has too many pixels to process, so nothing was stored.",
    hint: `An image may be at most ${COUNT} pixels. Save it smaller and upload it again.`,
    detail: "max_pixels",
  },
  IMAGE_ANIMATED: {
    kind: "validation",
    message: "That image has more than one frame, so nothing was stored.",
    hint: "Upload a single still frame instead.",
  },
  PDF_MALFORMED: {
    kind: "validation",
    message: "That PDF is damaged or incomplete, so nothing was stored.",
    hint: "Re-export it from the application that produced it.",
  },
  PDF_ACTIVE_CONTENT: {
    kind: "validation",
    message: "That PDF carries active content, so nothing was stored.",
    hint: "Documents are stored for people to read, not to run. Re-export it without scripts, launch actions or embedded files.",
  },
  PDF_ENCRYPTED: {
    kind: "validation",
    message: "That PDF is encrypted, so it could not be inspected and nothing was stored.",
    hint: "Remove the password protection and upload it again.",
  },
  PDF_UNINSPECTABLE: {
    kind: "validation",
    message: "Part of that PDF could not be inspected, so nothing was stored.",
    hint: "A file this check cannot see into is refused rather than accepted on trust. Re-export it with plain compression.",
  },
};

/* -------------------------------------------------------------------------- */
/* §11 rows 4–7 and 9 — the generic platform states                            */
/* -------------------------------------------------------------------------- */

/**
 * The states documents *inherit* rather than add.
 *
 * Rows 4–7 and 9 all carry `HTTP_ERROR` (`main.py:169`), so they are told apart
 * by status alone — and 403 covers three different facts whose own message is
 * the only thing that distinguishes them, which is why this copy defers to the
 * server's sentence where there is one. The password-change 403 never reaches
 * here: `useRefusalHandler` recognises it from `X-Sigma-Auth-State` and routes
 * to the change-password screen before any copy is chosen.
 *
 * On an eagerly-refused **read** the body is never parsed (`eagerErrorStatuses`),
 * so `code` is the transport's own `unauthenticated`/`forbidden`/`not_found`
 * rather than `HTTP_ERROR`. Both spellings land on the same entry, because the
 * status is the whole answer.
 */
const STATUS_COPY: Record<number, Copy> = {
  401: {
    kind: "refused",
    message: "Your session has ended, so nothing was saved.",
    hint: "Sign in again — the records on this screen have been cleared.",
  },
  403: {
    kind: "refused",
    message: "The server refused this request, so nothing was saved.",
    hint: null,
  },
  404: {
    // §1.2: one indistinguishable response for a denied area, authority `none`,
    // a missing row and a cross-project id. One sentence, no branch.
    kind: "refused",
    message: "That document is not available.",
    hint: null,
  },
};

/* -------------------------------------------------------------------------- */
/* Resolution                                                                  */
/* -------------------------------------------------------------------------- */

function render(copy: Copy, error: ApiError): DeliveryMessage {
  let hint = copy.hint;
  if (hint !== null && copy.detail) {
    const number = detailNumber(error, copy.detail);
    // The limit is the server's or it is not stated: a sentence with a number
    // this app chose would be a claim about a rule it does not own.
    hint = number === null ? null : hint.replace(COUNT, number.toLocaleString("en-US"));
  }
  return {
    kind: copy.kind,
    message: copy.message,
    hint,
    fields: error.status === 422 ? fieldErrors(error) : {},
    refetch: copy.refetch ?? false,
    retryable: copy.retryable ?? false,
  };
}

/**
 * One documents refusal, classified — the §11 state it is, in words.
 *
 * Order matters. `details.reason` is checked first, because row 27 is the one
 * code that is eleven states; then the code table, which covers every other row
 * including the Built codes documents reuse; then the generic platform statuses
 * of rows 4–9 and 31; and only then the shared `deliveryMessage`, which answers
 * for the things that are not §11 states at all — a dropped connection, and the
 * four refusals this client raises itself before anything is sent.
 */
export function documentMessage(error: unknown): DeliveryMessage | null {
  if (error === null || error === undefined) return null;
  if (!(error instanceof ApiError)) return deliveryMessage(error);
  // Raised here, never sent: the shared copy already says so correctly, and it
  // is the one branch that must not be read as a server answer.
  if (wasNotSent(error)) return deliveryMessage(error);

  const reason = documentRejectedReason(error);
  if (reason) {
    const rendered = render(REJECTED_COPY[reason], error);
    // `PDF_ACTIVE_CONTENT` carries `details.found`, the key class only (§4.2
    // step 6) — the one piece of the server's finding it is allowed to publish.
    const found = reason === "PDF_ACTIVE_CONTENT" ? detailText(error, "found") : null;
    return found === null ? rendered : { ...rendered, hint: `${rendered.hint ?? ""} Found: ${found}.`.trim() };
  }

  const code = documentErrorCode(error);
  const copy = code === null ? undefined : CODE_COPY[code];
  if (copy) {
    const rendered = render(copy, error);
    // A 415 names the six types it would have accepted (§11 row 26).
    if (code === "DOCUMENT_TYPE_UNSUPPORTED") {
      const allowed = detailText(error, "allowed_media_types");
      return allowed === null ? rendered : { ...rendered, hint: `This project accepts ${allowed}.` };
    }
    return rendered;
  }

  const byStatus = STATUS_COPY[error.status];
  if (byStatus) {
    const rendered = render(byStatus, error);
    /* A 403 is three different facts (rows 5, 6 and 8) and only the server's own
       sentence separates two of them, so it is preferred where there is one —
       and `parseError` only ever fills `message` from the response. */
    if (error.status === 403 && error.message && !/^Request failed with status/.test(error.message)) {
      return { ...rendered, message: error.message };
    }
    return rendered;
  }

  return deliveryMessage(error);
}

/* -------------------------------------------------------------------------- */
/* What a refusal means for the screen around it                               */
/* -------------------------------------------------------------------------- */

/**
 * Does this refusal leave this tab's reads stale? — `Copy.refetch`, read back
 * out of the one table that owns it.
 *
 * Every entry with `refetch: true` has a hint that *says so* ("The history has
 * been reloaded", "The screen has been reloaded with it"), and a sentence like
 * that is a claim: `useDeliveryWrite` refetches for 412, 428 and an unknown
 * outcome on its own, but the twelve 409s here are states only this table knows
 * about. Passed to the write hook as `staleAfter` so the copy and the refetch
 * cannot drift apart — there is one list, and it is the one the person reads.
 */
export function documentReadsStale(error: unknown): boolean {
  return documentMessage(error)?.refetch === true;
}

/**
 * Is this refusal about the document, or about the credential that sent it?
 *
 * §11 row 8 is the one 403 on this tab that is decided *before* any object is
 * looked up (§5.5: `require_human_session` runs on the decision route ahead of
 * the lookup), so it says nothing about whether this document exists or is
 * visible. Treated as a concealment it buried the project's reads and replaced
 * the record with the generic not-found — which took its own explanation, the
 * one §12.3 lists for that row, off the screen.
 *
 * Everything else keeps the burial, including every other 403: a refusal this
 * table does not recognise is a refusal of the record.
 */
export function documentRefusalConceals(error: unknown): boolean {
  return documentErrorCode(error) !== "APPROVAL_REQUIRES_HUMAN_SESSION";
}

/* -------------------------------------------------------------------------- */
/* `allowed_actions.reason`, rendered                                          */
/* -------------------------------------------------------------------------- */

/**
 * Reasons worth putting in front of a person on a *disabled* control: each one
 * names something they can do about it. The rest are states this screen already
 * shows — an archived document wears an Archived chip, a superseded revision is
 * visibly not the latest, a decided one shows its decision — so the control is
 * omitted instead of restating what is on screen beside it.
 */
const EXPLAINED_REASONS = new Set<DocumentErrorCode>([
  "SELF_APPROVAL_FORBIDDEN",
  "DOCUMENT_REVISION_LIMIT_REACHED",
  "EXPORT_TOO_LARGE",
]);

export function isExplainedReason(code: DocumentErrorCode | null | undefined): boolean {
  return !!code && EXPLAINED_REASONS.has(code);
}

/** The human form of one `allowed_actions.reason`. */
export function documentReasonText(code: DocumentErrorCode | null | undefined): string {
  if (!code) return "";
  const copy = CODE_COPY[code];
  if (!copy) return code;
  // Without the ", so nothing was saved" tail: nothing was attempted here.
  return copy.message.replace(/, so nothing was (saved|stored|uploaded|added|changed|sent)\.$/, ".");
}

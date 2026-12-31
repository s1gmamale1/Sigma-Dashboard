/**
 * Every state the documents API can answer with, in words.
 *
 * Plan §11 is the single source of the exact numbers and the exact codes, and
 * §12.3 holds this tab to **43 forceable states** — its 33 rows, minus row 27,
 * plus row 27's 11 `DOCUMENT_REJECTED` reasons. The tables below have one entry
 * per state, and `documentMessage` (`./errors`) resolves any refusal to exactly
 * one of them, because the failure §12.3 exists to prevent is an unexplained
 * blank panel.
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
 *
 * The tables live apart from the resolution in `./errors` for one reason: the
 * shared `REASONS` table (`../shared/errors`) is exhaustive over the contract's
 * whole `DeliveryErrorCode` union, which since commit 80aade6 includes these
 * eighteen W6 codes — so it has to say something about each of them, and what it
 * says must be *this* sentence rather than a second wording of it. This module
 * imports no value from anywhere, so the shared table can read it without a
 * cycle.
 */
import type { DeliveryErrorCode } from "../../../lib/deliveryApi";
import type { DocumentErrorCode, DocumentRejectedReason } from "../../../lib/documentTypes";
import type { DeliveryErrorKind } from "../shared/errors";

/** One state's copy. `detail` may quote one allowlisted number out of §11. */
export interface Copy {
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

export const COUNT = "{n}";

/* -------------------------------------------------------------------------- */
/* §11 rows 1–32 and 23b, by `error.code`                                      */
/* -------------------------------------------------------------------------- */

/**
 * Every code with an entry of its own below: §11's rows, minus row 27 (there it
 * is `details.reason` that is the state, not the code) and minus `HTTP_ERROR`
 * (rows 4–9, which `STATUS_COPY` answers by status). Exhaustive on purpose — a
 * code the contract adds has to be given words here, not silently fall through.
 */
export type DocumentCopyCode = Exclude<DocumentErrorCode, "DOCUMENT_REJECTED" | "HTTP_ERROR">;

export const CODE_COPY: Record<DocumentCopyCode, Copy> = {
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

/**
 * `CODE_COPY` read by any document code — `undefined` for the two it does not
 * cover, which is what lets `documentMessage` fall through to `STATUS_COPY` and
 * to the reason table. The cast is the one place the narrower key type is
 * widened, so every caller keeps the `undefined` the lookup really can return.
 */
export function codeCopy(code: DocumentErrorCode): Copy | undefined {
  return (CODE_COPY as Partial<Record<DocumentErrorCode, Copy>>)[code];
}

/* -------------------------------------------------------------------------- */
/* §11 row 27 — the 11 `DOCUMENT_REJECTED` reasons                             */
/* -------------------------------------------------------------------------- */

/**
 * Every reason is the *same* status and code (422 `DOCUMENT_REJECTED`); only
 * `details.reason` tells them apart, which is why they are 11 UI states and not
 * one. Each says what about the bytes was refused and, where the plan allows it,
 * which limit.
 */
export const REJECTED_COPY: Record<DocumentRejectedReason, Copy> = {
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

/**
 * Row 27's umbrella sentence — the one thing true of all eleven reasons.
 *
 * `DOCUMENT_REJECTED` is not a UI state on this tab (`CODE_COPY` deliberately
 * has no entry for it: `documentMessage` reads `details.reason` first and lands
 * on one of the eleven above). It is still a member of the contract's
 * `DeliveryErrorCode` union, so the shared `REASONS` table has to name it, and
 * what that table has is the code alone — no `details`, so no reason. This says
 * only what the code itself carries: the file's own contents were refused, and
 * §4.2 stores nothing when they are.
 */
export const REJECTED_UMBRELLA = "That file's contents were refused, so nothing was stored.";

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
export const STATUS_COPY: Record<number, Copy> = {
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
/* The same sentences as a *reason*                                            */
/* -------------------------------------------------------------------------- */

/**
 * One refusal sentence, with its "so nothing was saved" tail removed.
 *
 * A refusal says what happened to the change; a *reason* — on a disabled
 * control, or in the shared `REASONS` table — is about a change nobody has tried
 * yet, so the tail would be a claim about a request that was never sent.
 */
export function reasonForm(message: string): string {
  return message.replace(/, so nothing was (saved|stored|uploaded|added|changed|sent)\.$/, ".");
}

/**
 * The eighteen codes commit 80aade6 added to `DeliveryErrorBody.code` — the W6
 * members of the union, in the order `DOCUMENT_ERROR_CODES` publishes them.
 *
 * Listed rather than derived because there is no runtime form of the generated
 * union to subtract the older codes from. The compiler still holds the list from
 * both ends: `satisfies` here refuses a name that is not in both the contract's
 * union and §11's, and the spread into `REASONS` (`../shared/errors`) makes a
 * nineteenth union member a missing key again — which is the error commit
 * 80aade6 produced and this table answers.
 */
export const W6_DELIVERY_CODES = [
  "APPROVAL_REQUIRES_HUMAN_SESSION",
  "DOCUMENT_UPLOAD_TIMEOUT",
  "DOCUMENT_ARCHIVED",
  "DOCUMENT_NOT_ARCHIVED",
  "DOCUMENT_REVISION_LIMIT_REACHED",
  "REVISION_NOT_LATEST",
  "REVISION_ALREADY_DECIDED",
  "REVISION_ALREADY_LATEST",
  "SELF_APPROVAL_FORBIDDEN",
  "REVISION_SEQUENCE_CONFLICT",
  "EXPORT_EMPTY",
  "DOCUMENT_TOO_LARGE",
  "REQUEST_TOO_LARGE",
  "DOCUMENT_REENCODE_TOO_LARGE",
  "EXPORT_TOO_LARGE",
  "DOCUMENT_TYPE_UNSUPPORTED",
  "DOCUMENT_REJECTED",
  "MULTIPART_INVALID",
] as const satisfies readonly Extract<DeliveryErrorCode, DocumentErrorCode>[];

export type W6DeliveryCode = (typeof W6_DELIVERY_CODES)[number];

/**
 * The W6 codes as the shared `REASONS` table states them: §11's own sentence,
 * in reason form. Built from `CODE_COPY` rather than written again, so the
 * documents panel and every shared control say the same thing about one code.
 */
export const W6_REASONS: Record<W6DeliveryCode, string> = Object.fromEntries(
  W6_DELIVERY_CODES.map((code) => [
    code,
    // Row 27 is the one W6 code with no `CODE_COPY` entry, by design.
    reasonForm(code === "DOCUMENT_REJECTED" ? REJECTED_UMBRELLA : CODE_COPY[code].message),
  ]),
) as Record<W6DeliveryCode, string>;

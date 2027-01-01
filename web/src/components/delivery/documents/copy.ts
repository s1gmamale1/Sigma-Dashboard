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

/**
 * What one state says to a **read** — the list, the record, the revision
 * history, a single-revision download, an export — or `null` when it has
 * nothing to say to one.
 *
 * **Selected, never filtered.** The first answer to finding W6-I4 derived a
 * read's sentence by cutting the claim about a change out of the write's, which
 * leaves in front of a reader every phrasing the cut does not recognise: a
 * forced `GET` still said *"The whole upload was larger than the server
 * accepts."* (row 23b), *"The upload was not formed the way the server
 * expects."* (row 28) and *"The history has been reloaded. Try the upload
 * again."* (row 18) — three claims about an upload a read never started (review
 * `i4-review2`, Important 1). A filter with three phrasings round it is not a
 * classification, so each state now *states* its read answer, and `null` means
 * it has none: the surface then says what it could not get
 * (`READ_FAILURE_MESSAGE`, or the surface's own `fallback`), which is the
 * sentence the W5 screens have used all along.
 *
 * The rule every entry below follows: a read may repeat what is true of the
 * **records** or of **this read** — "This document is archived.", "There is
 * nothing here to export.", "Your session has ended." — and may repeat nothing
 * about a change: not the upload that was weighed, the key that was spent, the
 * version that was named or the decision that was refused, and not what to do to
 * send any of them again.
 */
export interface ReadCopy {
  message: string;
  /**
   * Absent or `null` where the write's hint is advice for a change — "Try the
   * upload again", "Save it smaller and upload it again", "Decide on that one".
   * A read has nothing to re-send, so that advice is about a request nobody
   * made.
   */
  hint?: string | null;
}

/** One state's copy. `detail` may quote one allowlisted number out of §11. */
export interface Copy {
  kind: DeliveryErrorKind;
  message: string;
  hint: string | null;
  /**
   * The same state as the answer to a read — required, so a state the contract
   * adds has to declare what a read may say about it rather than inheriting the
   * write's sentence by default. See `ReadCopy`.
   */
  read: ReadCopy | null;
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
    // The whole state is a header only a write sends.
    read: null,
    refetch: true,
  },
  /* 2 — 400 */
  IDEMPOTENCY_KEY_REQUIRED: {
    kind: "precondition",
    message: "This change did not carry a request key, so nothing was saved.",
    hint: "Try the change again.",
    read: null,
  },
  /* 3 — 400 */
  IDEMPOTENCY_KEY_INVALID: {
    kind: "precondition",
    message: "The request key could not be read, so nothing was saved.",
    hint: `A request key may be at most ${COUNT} characters.`,
    // A `GET` carries no request key, so both the sentence and its limit are
    // about a header this read never sent.
    read: null,
    detail: "max_length",
  },
  /* 8 — 403 */
  APPROVAL_REQUIRES_HUMAN_SESSION: {
    kind: "refused",
    message: "A decision on a revision has to come from a signed-in browser session.",
    hint: "Sign in in a browser and record the decision there — an API token cannot approve or reject.",
    // A rule about how a decision has to be made, not a claim about a change:
    // true of the credential in front of it either way (§11 row 8 is decided
    // before any object is looked up).
    read: {
      message: "A decision on a revision has to come from a signed-in browser session.",
      hint: "Sign in in a browser — an API token cannot approve or reject.",
    },
  },
  /* 10 — 408 */
  DOCUMENT_UPLOAD_TIMEOUT: {
    kind: "unknown",
    message: "The file did not finish uploading in time, so it is not known whether it was stored.",
    hint: "Retrying is safe — it will not store the file twice.",
    read: null,
    refetch: true,
    retryable: true,
  },
  /* 11 — 409 */
  DOCUMENT_ARCHIVED: {
    kind: "conflict",
    message: "This document is archived, so nothing was changed.",
    hint: "Unarchive it first — that is the only change an archived document accepts.",
    // A fact the records carry. The hint is the change half and goes.
    read: { message: "This document is archived." },
    refetch: true,
  },
  /* 12 — 409 */
  DOCUMENT_NOT_ARCHIVED: {
    kind: "conflict",
    message: "This document is not archived, so there is nothing to unarchive.",
    hint: null,
    // "Nothing to unarchive" is about a change; what is left — "this document is
    // not archived" — explains nothing to somebody whose read failed.
    read: null,
    refetch: true,
  },
  /* 13 — 409 */
  DOCUMENT_REVISION_LIMIT_REACHED: {
    kind: "conflict",
    message: "This document has as many revisions as it can hold, so nothing was added.",
    hint: `A document keeps at most ${COUNT} revisions. Start a new document instead.`,
    // The count is the record's; "start a new document instead" is advice for a
    // change.
    read: { message: "This document has as many revisions as it can hold." },
    detail: "max_revisions",
    refetch: true,
  },
  /* 14 — 409 */
  REVISION_NOT_LATEST: {
    kind: "conflict",
    message: "A decision can only be recorded on the latest revision, so nothing was saved.",
    hint: "A newer revision has landed. Decide on that one.",
    read: { message: "A decision can only be recorded on the latest revision." },
    refetch: true,
  },
  /* 15 — 409 */
  REVISION_ALREADY_DECIDED: {
    kind: "conflict",
    message: "That revision already carries a decision, so nothing was saved.",
    hint: "A decision cannot be reversed. Upload a new revision and decide on that one.",
    read: { message: "That revision already carries a decision." },
    refetch: true,
  },
  /* 16 — 409 */
  REVISION_ALREADY_LATEST: {
    kind: "conflict",
    message: "That revision is already the latest, so there is nothing to restore.",
    hint: null,
    read: { message: "That revision is already the latest." },
    refetch: true,
  },
  /* 17 — 409 */
  SELF_APPROVAL_FORBIDDEN: {
    kind: "conflict",
    message: "You cannot decide on a revision you uploaded yourself, so nothing was saved.",
    hint: "Ask another manager, or an admin, to record the decision.",
    read: { message: "You cannot decide on a revision you uploaded yourself." },
    refetch: true,
  },
  /* 18 — 409 */
  REVISION_SEQUENCE_CONFLICT: {
    kind: "conflict",
    message: "Another revision landed first, so nothing was added.",
    hint: "The history has been reloaded. Try the upload again.",
    /* Both halves are about an upload this read never started — the race it
       lost, the history it reloaded, and the retry it asks for. One of the three
       `i4-review2` found still reaching a reader through the filter. */
    read: null,
    refetch: true,
  },
  /* 19 — 409 */
  EXPORT_EMPTY: {
    kind: "conflict",
    message: "There is nothing here to export.",
    hint: null,
    // An export *is* a read, and this is what it found.
    read: { message: "There is nothing here to export." },
    refetch: true,
  },
  /* 20 — 409 */
  IDEMPOTENCY_KEY_REUSED: {
    kind: "conflict",
    message: "That request key was already used for a different change, so nothing was saved.",
    hint: "Start the change again.",
    read: null,
    refetch: true,
  },
  /* 21 — 409 */
  IDEMPOTENCY_IN_PROGRESS: {
    kind: "conflict",
    message: "The same change is still being saved.",
    hint: "Wait for it to finish, then reload the record.",
    read: null,
    refetch: true,
  },
  /* 22 — 412 */
  VERSION_CONFLICT: {
    kind: "stale",
    message: "This document changed while you were working on it, so nothing was saved.",
    hint: `The document is now at version ${COUNT}. The screen has been reloaded with it.`,
    read: null,
    detail: "current_version",
    refetch: true,
  },
  /* 23 — 413 */
  DOCUMENT_TOO_LARGE: {
    kind: "too_large",
    message: "That file is larger than this document type accepts, so nothing was uploaded.",
    hint: `The limit for the type you chose is ${COUNT} bytes.`,
    // The file weighed and the type chosen are both this upload's.
    read: null,
    detail: "max_bytes",
  },
  /* 23b — 413 */
  REQUEST_TOO_LARGE: {
    kind: "too_large",
    message: "The whole upload was larger than the server accepts, so nothing was uploaded.",
    hint: `A single upload may be at most ${COUNT} bytes, file and form together.`,
    // `i4-review2`, Important 1: the filter let this headline through a forced
    // `GET`, which had never uploaded anything.
    read: null,
    detail: "request_max_bytes",
  },
  /* 24 — 413 */
  DOCUMENT_REENCODE_TOO_LARGE: {
    kind: "too_large",
    message: "That image became too large when it was re-encoded as PNG, so nothing was stored.",
    hint: `A stored file may be at most ${COUNT} bytes. Save it smaller and upload it again.`,
    // Re-encoding happens on the way in (§4.3): nothing came in on a read.
    read: null,
    detail: "max_bytes",
  },
  /* 25 — 413 */
  EXPORT_TOO_LARGE: {
    kind: "too_large",
    message: "This export is larger than the server will assemble, so nothing was sent.",
    hint: `An export may cover at most ${COUNT} bytes. Export one document at a time instead.`,
    // The export is the read that failed, and both the limit and the narrower
    // export to try instead are about that read.
    read: {
      message: "This export is larger than the server will assemble.",
      hint: `An export may cover at most ${COUNT} bytes. Export one document at a time instead.`,
    },
    detail: "max_bytes",
  },
  /* 26 — 415 */
  DOCUMENT_TYPE_UNSUPPORTED: {
    kind: "validation",
    message: "That kind of file is not accepted here, so nothing was uploaded.",
    hint: null,
    // "Not accepted here" is about what a write may send.
    read: null,
  },
  /* 28 — 422 */
  MULTIPART_INVALID: {
    kind: "validation",
    message: "The upload was not formed the way the server expects, so nothing was stored.",
    hint: "Choose the file again and retry.",
    // `i4-review2`, Important 1: a read sends no multipart body.
    read: null,
  },
  /* 29 — 422 */
  VALIDATION_ERROR: {
    kind: "validation",
    message: "Some of what was entered could not be saved.",
    hint: null,
    read: null,
  },
  /* 30 — 428 */
  IF_MATCH_REQUIRED: {
    kind: "precondition",
    message: "This change did not name the version it was replacing, so nothing was saved.",
    hint: "The record has been reloaded. Try the change again.",
    read: null,
    refetch: true,
  },
  /* 31 — 500 */
  INTERNAL_ERROR: {
    kind: "unknown",
    message: "Something went wrong on the server, so it is not known whether this change was saved.",
    hint: "Retrying is safe — it will not apply the change twice.",
    /* `i4-review2`, Important 2: W5 parity. A 500 on a *write* leaves the
       outcome unknown and says so; on a read it leaves no outcome at all, and
       the three W5 screens beside this tab answer it with "These records are
       unavailable right now." — the same server, the same fault, one sentence.
       Naming the server's own failure told the reader nothing they could act on
       that the fallback and its Retry do not. */
    read: null,
    refetch: true,
    retryable: true,
  },
  /* 32 — 503 */
  WRITE_CONFLICT_RETRY: {
    kind: "conflict",
    message: "The document was busy, so nothing was saved.",
    hint: "Try again in a moment.",
    // The server said it was busy, which is as true of a read as of a write —
    // and "in a moment" is the advice for the Retry beside it.
    read: { message: "The document was busy.", hint: "Try again in a moment." },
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
 *
 * Their read face is the finding about the *file* without the claim about what
 * became of it — a fact the records carry, which §12.3 asks to be said rather
 * than swallowed ("an unexplained blank panel is the failure these prevent").
 * Every one of their hints, though, is advice for sending the file again
 * ("Send it as the type it actually is", "upload it again", "Re-export it"), and
 * a read has nothing to send, so not one of them survives into a read.
 */
export const REJECTED_COPY: Record<DocumentRejectedReason, Copy> = {
  EMPTY_FILE: {
    kind: "validation",
    message: "That file is empty, so nothing was stored.",
    hint: "Choose a file with content in it.",
    read: { message: "That file is empty." },
  },
  TYPE_MISMATCH: {
    kind: "validation",
    message: "The file's contents do not match the kind of file it was sent as, so nothing was stored.",
    hint: "Send it as the type it actually is.",
    read: { message: "The file's contents do not match the kind of file it was sent as." },
  },
  TEXT_NOT_UTF8: {
    kind: "validation",
    message: "That text file is not valid UTF-8, so nothing was stored.",
    hint: "Save it as UTF-8 and upload it again.",
    read: { message: "That text file is not valid UTF-8." },
  },
  TEXT_CONTAINS_NUL: {
    kind: "validation",
    message: "That text file contains a NUL byte, so nothing was stored.",
    hint: "Text files are stored byte for byte, and a NUL byte is not text.",
    read: { message: "That text file contains a NUL byte." },
  },
  IMAGE_DECODE_FAILED: {
    kind: "validation",
    message: "That image could not be read, so nothing was stored.",
    hint: "Re-save it as a PNG, JPEG or WebP and upload it again.",
    read: { message: "That image could not be read." },
  },
  IMAGE_TOO_MANY_PIXELS: {
    kind: "validation",
    message: "That image has too many pixels to process, so nothing was stored.",
    hint: `An image may be at most ${COUNT} pixels. Save it smaller and upload it again.`,
    read: { message: "That image has too many pixels to process." },
    detail: "max_pixels",
  },
  IMAGE_ANIMATED: {
    kind: "validation",
    message: "That image has more than one frame, so nothing was stored.",
    hint: "Upload a single still frame instead.",
    read: { message: "That image has more than one frame." },
  },
  PDF_MALFORMED: {
    kind: "validation",
    message: "That PDF is damaged or incomplete, so nothing was stored.",
    hint: "Re-export it from the application that produced it.",
    read: { message: "That PDF is damaged or incomplete." },
  },
  PDF_ACTIVE_CONTENT: {
    kind: "validation",
    message: "That PDF carries active content, so nothing was stored.",
    hint: "Documents are stored for people to read, not to run. Re-export it without scripts, launch actions or embedded files.",
    // The key class `documentMessage` appends ("Found: /JavaScript.") is the
    // server's own finding about the file and survives on a read; the rest of
    // the hint is how to re-export it.
    read: { message: "That PDF carries active content." },
  },
  PDF_ENCRYPTED: {
    kind: "validation",
    message: "That PDF is encrypted, so it could not be inspected and nothing was stored.",
    hint: "Remove the password protection and upload it again.",
    read: { message: "That PDF is encrypted, so it could not be inspected." },
  },
  PDF_UNINSPECTABLE: {
    kind: "validation",
    message: "Part of that PDF could not be inspected, so nothing was stored.",
    hint: "A file this check cannot see into is refused rather than accepted on trust. Re-export it with plain compression.",
    read: { message: "Part of that PDF could not be inspected." },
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

/** The same umbrella as the answer to a read — see `ReadCopy`. */
export const REJECTED_READ_UMBRELLA = "That file's contents were refused.";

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
    // The session is the credential this read was sent with, and clearing the
    // records is what happened to this screen — neither is a change.
    read: {
      message: "Your session has ended.",
      hint: "Sign in again — the records on this screen have been cleared.",
    },
  },
  403: {
    kind: "refused",
    message: "The server refused this request, so nothing was saved.",
    hint: null,
    read: { message: "The server refused this request." },
  },
  404: {
    // §1.2: one indistinguishable response for a denied area, authority `none`,
    // a missing row and a cross-project id. One sentence, no branch.
    kind: "refused",
    message: "That document is not available.",
    hint: null,
    read: { message: "That document is not available." },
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

/**
 * The same eighteen codes as the answer to a **read**, `null` where the state
 * has no read answer at all (`ReadCopy`).
 *
 * The shared classifier reaches these sentences by code rather than through this
 * tab's tables — a 409 or a 422 it answers with `reasonText` — so it needs the
 * read face of each by code too. Without it, `deliveryMessage(error, "read")`
 * published the write's reason form for codes whose whole subject is a change:
 * a 409 `REQUEST_TOO_LARGE` read back as *"The whole upload was larger than the
 * server accepts."*, which is `i4-review2`'s finding arriving by the one route
 * the documents tables do not own.
 */
export const W6_READ_REASONS: Record<W6DeliveryCode, string | null> = Object.fromEntries(
  W6_DELIVERY_CODES.map((code) => [
    code,
    code === "DOCUMENT_REJECTED" ? REJECTED_READ_UMBRELLA : CODE_COPY[code].read?.message ?? null,
  ]),
) as Record<W6DeliveryCode, string | null>;

/**
 * Delivery error codes, turned into something a person can act on.
 *
 * The backend publishes a stable `error.code` per refusal; the copy lives here,
 * once, so every screen says the same thing. Nothing here invents a cause: a
 * code this build does not know keeps the server's own `message`.
 */
import { ApiError } from "../../../lib/api";
import {
  currentVersionOf,
  deliveryErrorCode,
  fieldErrors,
  isIfMatchRequired,
  isVersionConflict,
  outcomeUnknown,
  wasNotSent,
  type DeliveryErrorCode,
} from "../../../lib/deliveryApi";
import { W6_READ_REASONS, W6_REASONS, type W6DeliveryCode } from "../documents/copy";

/**
 * One sentence per code in the contract's `DeliveryErrorCode` union.
 *
 * Exhaustive by type, deliberately: the union is generated from the backend's
 * own enum, so a code a later contract adds is a missing key here and fails the
 * typecheck rather than reaching a person as its own raw name.
 *
 * Exported for the test that reads every entry — because the compiler forces
 * each union member to be a key, the object's own keys at runtime *are* the
 * union, which is the only way a test can walk a type.
 */
export const REASONS: Record<DeliveryErrorCode, string> = {
  IF_MATCH_REQUIRED: "This change has to name the version it is replacing.",
  IF_MATCH_INVALID: "The version this change named could not be read.",
  IDEMPOTENCY_KEY_REQUIRED: "This change has to carry a request key.",
  IDEMPOTENCY_KEY_INVALID: "The request key could not be read.",
  IDEMPOTENCY_KEY_REUSED: "That request key was already used for a different change.",
  IDEMPOTENCY_IN_PROGRESS: "The same change is still being saved. Wait for it to finish.",
  VERSION_CONFLICT: "Someone else changed this record first.",
  SLUG_TAKEN: "That short name is already in use.",
  INVALID_TRANSITION: "This status change is not allowed from here.",
  ALREADY_MEMBER: "That person is already on this project.",
  MEMBER_ROLE_NOT_ELIGIBLE: "Only an admin or a manager account can be a project manager.",
  LAST_MANAGER: "A project keeps at least one manager.",
  MEMBER_HAS_TASKS: "This person still has tasks on the project.",
  MILESTONE_TITLE_TAKEN: "Another milestone on this project already has that title.",
  MILESTONE_NOT_EMPTY: "This milestone still has tasks in it.",
  ASSIGNEE_NOT_MEMBER: "That person is not a member of this project.",
  FIELD_NOT_PERMITTED: "You may not change that field on this record.",
  WEIGHT_INVALID: "The weight is outside the range this project allows.",
  WEIGHT_IMMUTABLE: "The weight of committed or accepted work cannot be changed.",
  SCOPE_UNCHANGED: "Nothing in scope would change.",
  CANNOT_UNCOMMIT_ACCEPTED: "Accepted work cannot be taken out of scope.",
  BASELINE_UNCHANGED: "The baseline already matches the current scope.",
  SELF_ACCEPTANCE_FORBIDDEN: "You cannot accept work you submitted yourself.",
  TASK_NOT_IN_REVIEW: "This task is not waiting for a decision.",
  PROJECT_ALREADY_LINKED: "This project already has a repository link.",
  REPO_ALREADY_LINKED: "That repository is already linked to another project.",
  ICON_EMPTY: "The image file was empty.",
  ICON_TOO_LARGE: "The image is larger than 2 MB.",
  ICON_UNSUPPORTED_FORMAT: "Use a PNG, JPEG or WebP image.",
  ICON_INVALID_IMAGE: "That file could not be read as an image.",
  ICON_DIMENSIONS_EXCEEDED: "The image is larger than the maximum size.",
  ICON_ANIMATED: "Animated images cannot be used as a project icon.",
  ICON_UPLOAD_TIMEOUT: "The upload took too long. Try again.",
  USER_HAS_DELIVERY_HISTORY: "This account has delivery history and cannot be removed.",
  WRITE_CONFLICT_RETRY: "The record was busy. Try again.",
  /* The eighteen W6 document codes (commit 80aade6). Their sentences are the
     documents tab's own §11 copy, in reason form, reused from the one table
     that owns them (`../documents/copy`) rather than written a second time —
     a shared control and the documents panel describing one code differently
     is the drift this import exists to make impossible. `../documents/copy`
     imports no value of its own, so there is no cycle back into this file. */
  ...W6_REASONS,
};

/** The human form of one `ActionState.reason` / `error.code`. */
export function reasonText(code: string | null | undefined): string {
  if (!code) return "";
  return REASONS[code as DeliveryErrorCode] ?? code;
}

export type DeliveryErrorKind =
  | "stale"
  | "precondition"
  | "conflict"
  | "validation"
  | "too_large"
  | "rate_limited"
  | "unknown"
  | "not_sent"
  | "refused"
  /**
   * A **read** could not be had. Never a write's: `unknown` is the write's
   * settled-but-unconfirmed outcome, and the whole point of this member is that
   * a read has no outcome to be unsure about — see `asReadFailure`.
   */
  | "unavailable";

/**
 * Which half of the contract a failed call was: asking for records, or changing
 * them.
 *
 * It selects *copy*, not classification. A read and a write can fail in exactly
 * the same way — a dropped connection, a 500 — and the status is the same fact
 * either way; what differs is what may be said about it. A write that nobody
 * answered leaves an outcome genuinely unknown ("it is not known whether this
 * change was saved"), and a read leaves none at all, because it attempted
 * nothing.
 */
export type DeliveryIntent = "read" | "write";

/**
 * The copy for a refusal this client raised itself, before anything was sent.
 *
 * Each one is a certainty, which is what separates them from the `unknown`
 * branch below: no request left the browser, so nothing changed, and there is
 * nothing to re-send. They are told apart by code rather than folded into one
 * sentence because they ask for different things — one is "somebody took this
 * away from you", one is "not on this screen", one is "wait".
 */
const NOT_SENT_COPY: Record<string, { message: string; hint: string | null }> = {
  action_withdrawn: {
    message: "This change is no longer available to you, so nothing was sent.",
    hint: "The record has been reloaded. Check it — someone may have changed who can do this.",
  },
  read_only_surface: {
    message: "This screen is read-only on a small screen, so nothing was sent.",
    hint: "Open the project on a wider screen to make changes.",
  },
  write_in_flight: {
    message: "This change is already being saved.",
    hint: "Wait for it to finish.",
  },
  no_intent: {
    message: "There is nothing to retry.",
    hint: null,
  },
};

export interface DeliveryMessage {
  kind: DeliveryErrorKind;
  /** One sentence naming what happened. */
  message: string;
  /** What to do about it, when there is something to do. */
  hint: string | null;
  /** 422 only: the server's per-field messages. */
  fields: Record<string, string>;
  /** The reads behind this screen are now known to be stale. */
  refetch: boolean;
  /** Retrying is safe and should reuse the same request key. */
  retryable: boolean;
}

/* -------------------------------------------------------------------------- */
/* A failed read                                                               */
/* -------------------------------------------------------------------------- */

/**
 * What a failed read says when it has nothing else it may honestly say — the
 * sentence the W5 screens have shown all along (`ScreenState`, `project/parts`),
 * now the fallback every delivery read shares.
 */
export const READ_FAILURE_MESSAGE = "These records are unavailable right now.";

/**
 * This area's vocabulary **for changes**, as both copy tables write it.
 *
 * A read attempted no change, so a sentence carrying any of these is a claim
 * about something that never happened — which is the whole of finding W6-I4: a
 * documents read that dropped its connection said *"The change could not be
 * confirmed, so it is not known whether it was saved. / Retrying is safe — it
 * will not apply the change twice."* under a Retry, while the W5 screens beside
 * it said only that the records could not be had.
 *
 * Claims, not topics. A sentence may name a past change the *records* carry and
 * still be honest on a read — "a revision you uploaded yourself" (§11 row 17),
 * "the kind of file it was sent as" (row 27) — so the bare verbs are not in
 * here; what is in here is the phrasing that asserts something about **this**
 * request, including "did not finish uploading", which is row 10 claiming an
 * upload that a `GET` never started.
 */
const CHANGE_CLAIM =
  /\bchanges?\b|\bchanged\b|\bsaved\b|\bstored\b|did not finish uploading|not known whether|could not be confirmed|retrying is safe|nothing was (?:saved|stored|uploaded|added|changed|sent)/i;

/**
 * One refusal sentence with its claim about a change removed, or `null` when
 * there is nothing left that is about the read.
 *
 * Most of §11's sentences are two clauses — what the server found, and what
 * that meant for the change ("This document is archived, **so nothing was
 * changed**"). On a read the first clause is still true and worth saying (§12.3:
 * "an unexplained blank panel is the failure these prevent"), and only the
 * second has to go, so the tail is cut rather than the sentence replaced. Where
 * the *head* is itself about a change — every `If-Match`, idempotency and
 * version state, which no `GET` can answer with — there is nothing honest left
 * and the caller falls back to `READ_FAILURE_MESSAGE`.
 */
function withoutChangeClaim(message: string): string | null {
  const tail = /,\s+so\s([^.]*)\.$/i.exec(message);
  const head = tail !== null && CHANGE_CLAIM.test(tail[1]) ? `${message.slice(0, tail.index)}.` : message;
  return CHANGE_CLAIM.test(head) ? null : head;
}

/**
 * A read this client refused to send, in words about the read.
 *
 * `NOT_SENT_COPY` above says "this *change* is no longer available to you" —
 * true of the writes it was written for, and wrong on the one read that raises
 * these codes (`useAttachment`: a download whose action the server withdrew, an
 * export on a shell that draws no control for it). That hook raises the accurate
 * sentence itself, so on a read it is preferred over the table — but preferred,
 * not exempt: the same codes are minted in `deliveryApi` with the *write*
 * wording ("This change is already being saved."), so the error's own sentence
 * is put through the guard exactly as the table's is.
 */
const READ_NOT_SENT_HINT: Record<string, string> = {
  action_withdrawn: "Check the screen — this may no longer be offered.",
  read_only_surface: "Open the project on a wider screen.",
};

/**
 * The server's per-field messages, read back as a read's.
 *
 * `WriteNotice` renders every entry as its own `<field>: <text>` line, so a
 * field message is copy a person reads exactly like the headline above it — and
 * it reached them without passing the guard: a 422 on a read published
 * *"The change could not be confirmed, so it is not known whether it was
 * saved."* underneath a sanitized sentence. Each entry is cut the same way the
 * headline is, and one with nothing left that is about the read is dropped
 * rather than rewritten, because this app does not own the server's wording for
 * a field and has nothing honest to put in its place.
 *
 * What survives is the useful half: a `GET` rejected on its own query is
 * answered per parameter ("limit: Input should be less than or equal to 100"),
 * which claims nothing about a change and is the most specific thing the screen
 * can say.
 */
function readFields(fields: Record<string, string>): Record<string, string> {
  const kept: Record<string, string> = {};
  for (const [field, text] of Object.entries(fields)) {
    const own = withoutChangeClaim(text);
    if (own !== null) kept[field] = own;
  }
  return kept;
}

/**
 * The one hint either table writes *about* the fields below it
 * (`classify`'s 422 branch). When none of them survived `readFields` it points
 * at nothing, so it goes with them; every other hint is about the cause and is
 * judged on its own words.
 */
const FIELD_POINTER = /\bfields?\b[^.]*\bbelow\b/i;

/**
 * One classified refusal, re-read as the answer to a **read**.
 *
 * Structural, not per-screen: it is applied to whatever a read surface's
 * `describe` returns (`ScreenState`, and the documents tab's own read entry
 * point), so a table that grows a new entry — or a screen that passes the write
 * vocabulary to a read by mistake — cannot put the unknown-outcome copy back in
 * front of somebody whose records simply did not arrive. `unknown` is a write's
 * kind by construction and can never survive this function.
 *
 * Every piece of copy it carries goes through the guard, not just the headline:
 * the hint, the server's per-field messages (`WriteNotice` draws one line each)
 * and — in the `not_sent` branch — the error's own sentence. A guard applied to
 * one of the four is a guard with three ways round it, and two of them were
 * found this way.
 *
 * `fallback` names what could not be had where the surface knows better than
 * "these records": a revision download and a ZIP export are reads too, and a
 * panel sentence about records is not what a person who pressed Download is
 * owed.
 */
export function asReadFailure(
  detail: DeliveryMessage | null,
  error: unknown,
  fallback: string = READ_FAILURE_MESSAGE,
): DeliveryMessage | null {
  if (detail === null) return null;
  const unavailable = (): DeliveryMessage => ({
    kind: "unavailable",
    message: fallback,
    hint: null,
    fields: {},
    refetch: false,
    // A read is the one request that is always safe to repeat: it carries no
    // key, changes nothing, and a second one cannot land twice.
    retryable: true,
  });

  if (detail.kind === "not_sent") {
    const code = error instanceof ApiError ? error.code : "";
    const own = error instanceof ApiError && error.message.trim().length > 0 ? error.message : null;
    /* The error's own sentence first, then the table's — both through the guard.
       `useAttachment` mints the accurate one for the read that raises these
       codes, but `deliveryApi` mints the same codes for the write hook with the
       write wording, and taking `error.message` verbatim handed that wording
       straight back to a reader ("This change is already being saved.") through
       the one branch that reads the error instead of the table. */
    const message = (own === null ? null : withoutChangeClaim(own)) ?? withoutChangeClaim(detail.message);
    if (message === null) return unavailable();
    return { ...detail, message, hint: READ_NOT_SENT_HINT[code] ?? null, fields: {}, refetch: false, retryable: false };
  }

  const message = withoutChangeClaim(detail.message);
  if (message === null) return unavailable();
  const fields = readFields(detail.fields);
  const lost = Object.keys(fields).length === 0 && Object.keys(detail.fields).length > 0;
  const hint = detail.hint;
  return {
    ...detail,
    /* `unknown` is a write's kind by construction, and nothing this file
       classifies for a read produces one any more — `classify` answers the
       unknown-outcome branch with the fallback, and the documents tables answer
       it through `Copy.read: null`. This stays as the net it is named for: a
       `describe` written by hand, or a table entry that declares the kind
       carelessly, must not land a write's outcome on a read surface. */
    kind: detail.kind === "unknown" ? "unavailable" : detail.kind,
    message,
    hint: hint !== null && !CHANGE_CLAIM.test(hint) && !(lost && FIELD_POINTER.test(hint)) ? hint : null,
    fields,
    // Nothing was written, so nothing behind this screen moved: the records are
    // re-asked by the Retry the surface itself offers.
    refetch: false,
  };
}

/**
 * One refusal, classified. The 412/428 pair is the important one: both mean the
 * screen is holding a version the server has moved past, so both say the record
 * changed and both ask for a refetch — never a silent overwrite.
 *
 * `intent` selects the vocabulary, never the classification: a read that is
 * answered by `asReadFailure` is the same refusal, said without any claim about
 * a change (see `DeliveryIntent`).
 */
export function deliveryMessage(
  error: unknown,
  intent: DeliveryIntent = "write",
  fallback: string = READ_FAILURE_MESSAGE,
): DeliveryMessage | null {
  const detail = classify(error, intent, fallback);
  return intent === "read" ? asReadFailure(detail, error, fallback) : detail;
}

/**
 * The sentence a code gets in the vocabulary of `intent`, or `null` when the
 * code says nothing a read may repeat.
 *
 * The W6 codes have a read face of their own (`W6_READ_REASONS`, built from the
 * one table that owns §11's words), because a code's *reason form* is still the
 * write's subject: "The whole upload was larger than the server accepts." says
 * nothing about a change having been saved, and is still a claim that this
 * request uploaded something. Every other code keeps the shared table's sentence
 * and is judged, as before, by the guard in `asReadFailure`.
 */
function codeSentence(code: DeliveryErrorCode | null, intent: DeliveryIntent): string | null {
  if (intent === "read" && code !== null) {
    if (code in W6_READ_REASONS) return W6_READ_REASONS[code as W6DeliveryCode];
    if (NO_READ_ANSWER.has(code)) return null;
  }
  return code ? reasonText(code) : null;
}

/**
 * The delivery-wide codes a **read** can say nothing about.
 *
 * Two families, and what they have in common is that the thing they name is
 * only ever sent by a write: the request headers and validators of the
 * idempotency/`If-Match` protocol, and the bytes of an icon upload. Their
 * sentences carry no claim that anything was saved — "The request key could not
 * be read.", "Use a PNG, JPEG or WebP image." — which is exactly why the guard
 * below passes them on, and exactly what `i4-review2` found: a sentence about a
 * request this read did not make is as false as a sentence about a change it did
 * not attempt.
 *
 * The rest of `REASONS` is a state of the *records* ("That short name is already
 * in use.", "A project keeps at least one manager.") and stays readable on a
 * read, for the reason §12.3 gives: an unexplained panel is the failure the copy
 * exists to prevent.
 */
const NO_READ_ANSWER = new Set<DeliveryErrorCode>([
  "IF_MATCH_REQUIRED",
  "IF_MATCH_INVALID",
  "IDEMPOTENCY_KEY_REQUIRED",
  "IDEMPOTENCY_KEY_INVALID",
  "IDEMPOTENCY_KEY_REUSED",
  "IDEMPOTENCY_IN_PROGRESS",
  "VERSION_CONFLICT",
  "ICON_EMPTY",
  "ICON_TOO_LARGE",
  "ICON_UNSUPPORTED_FORMAT",
  "ICON_INVALID_IMAGE",
  "ICON_DIMENSIONS_EXCEEDED",
  "ICON_ANIMATED",
  "ICON_UPLOAD_TIMEOUT",
]);

function classify(
  error: unknown,
  intent: DeliveryIntent = "write",
  fallback: string = READ_FAILURE_MESSAGE,
): DeliveryMessage | null {
  if (error === null || error === undefined) return null;
  const code = deliveryErrorCode(error);
  const status = error instanceof ApiError ? error.status : 0;
  const serverMessage = error instanceof ApiError ? error.message : "The change could not be saved.";
  /** A read with nothing of its own left to say — see `asReadFailure`. */
  const unreadable = (): DeliveryMessage => ({
    kind: "unavailable",
    message: fallback,
    hint: null,
    fields: {},
    refetch: false,
    retryable: true,
  });

  if (isVersionConflict(error)) {
    const version = currentVersionOf(error);
    return {
      kind: "stale",
      message: "This record changed while you were working on it, so nothing was saved.",
      /* What was reloaded is the *screen's* copy of the record — an open edit
         draft keeps its own fields and the version it opened on, and says so
         itself (`DraftConflict`), because replacing what someone is typing is
         their decision, not a side effect of a refusal. */
      hint: version === null
        ? "The screen has been reloaded with the latest version."
        : `The record is now at version ${version}. The screen has been reloaded with it.`,
      fields: {},
      refetch: true,
      retryable: false,
    };
  }

  if (isIfMatchRequired(error)) {
    return {
      kind: "precondition",
      message: "This change did not name the version it was replacing, so nothing was saved.",
      hint: "The record has been reloaded. Try the change again.",
      fields: {},
      refetch: true,
      retryable: false,
    };
  }

  if (status === 409) {
    const message = code === null ? serverMessage : codeSentence(code, intent);
    if (message === null) return unreadable();
    return {
      kind: "conflict",
      message,
      hint: code === "WRITE_CONFLICT_RETRY" || code === "IDEMPOTENCY_IN_PROGRESS" ? "Try again in a moment." : null,
      fields: {},
      refetch: true,
      retryable: code === "WRITE_CONFLICT_RETRY",
    };
  }

  if (status === 422) {
    const fields = fieldErrors(error);
    const message = code === null ? "Some of what was entered could not be saved." : codeSentence(code, intent);
    if (message === null) return unreadable();
    return {
      kind: "validation",
      message,
      hint: Object.keys(fields).length > 0 ? "Check the fields marked below." : null,
      fields,
      refetch: false,
      retryable: false,
    };
  }

  if (status === 413) {
    // The only copy either table writes about a payload with no code to name it
    // — and a read sent none. (A documents read reaches its own 413 states
    // through `documentReadMessage`, which has §11's read copy for each.)
    if (intent === "read") return unreadable();
    return {
      kind: "too_large",
      message: "That file is larger than the server accepts.",
      hint: "Use a file under 2 MB.",
      fields: {},
      refetch: false,
      retryable: false,
    };
  }

  if (status === 429) {
    return {
      kind: "rate_limited",
      message: "Too many requests in a row.",
      hint: "Wait a moment and try again.",
      fields: {},
      refetch: false,
      retryable: true,
    };
  }

  // Before the status branches: these carry `status: 0`, which the unknown
  // branch would otherwise read as a dropped connection and answer with a Try
  // again button and "it is not known whether this change was saved".
  if (error instanceof ApiError && wasNotSent(error)) {
    const copy = NOT_SENT_COPY[error.code];
    return {
      kind: "not_sent",
      message: copy?.message ?? serverMessage,
      hint: copy?.hint ?? null,
      fields: {},
      refetch: false,
      retryable: false,
    };
  }

  if (outcomeUnknown(error)) {
    /* A read has no outcome to be unsure about, so this branch has no read face
       to write — the fallback its surface named is the whole answer.
       (`i4-review3`, Important.) Selected *before* the sentence is built rather
       than filtered after it, because the cut in `asReadFailure` only removes
       the claim: a 408 kept "The server did not answer in time.", which claims
       nothing and is still not what the three W5 screens beside this tab say
       for the same deadline. The 500/0 spelling happened to be caught by that
       cut — its head says "The change could not be confirmed" — which is the
       whole reason this was one status wide and not two. */
    if (intent === "read") return unreadable();
    return {
      kind: "unknown",
      message:
        status === 408
          ? "The server did not answer in time, so it is not known whether this change was saved."
          : "The change could not be confirmed, so it is not known whether it was saved.",
      // Retrying reuses the same request key, so a change that did land replays
      // its receipt instead of being applied twice.
      hint: "Retrying is safe — it will not apply the change twice.",
      fields: {},
      refetch: true,
      retryable: true,
    };
  }

  const message = code === null ? serverMessage : codeSentence(code, intent);
  if (message === null) return unreadable();
  return {
    kind: "refused",
    message,
    hint: null,
    fields: {},
    refetch: false,
    retryable: false,
  };
}

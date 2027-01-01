/**
 * Which words a documents refusal gets.
 *
 * The words themselves live in `./copy` — §11's table, one entry per forceable
 * state, shared with the delivery-wide reason table so one code cannot be
 * described two ways. This module is the resolution: the order the tables are
 * consulted in, and the three facts a refusal carries for the screen around it
 * (is the read stale, does it conceal the record, is it worth saying on a
 * disabled control).
 */
import { ApiError } from "../../../lib/api";
import { fieldErrors, wasNotSent } from "../../../lib/deliveryApi";
import {
  detailNumber,
  detailText,
  documentErrorCode,
  documentRejectedReason,
} from "../../../lib/documentsApi";
import type { DocumentErrorCode } from "../../../lib/documentTypes";
import { READ_FAILURE_MESSAGE, asReadFailure, deliveryMessage } from "../shared";
import type { DeliveryIntent, DeliveryMessage } from "../shared";
import { COUNT, REJECTED_COPY, STATUS_COPY, codeCopy, reasonForm, type Copy } from "./copy";

/* -------------------------------------------------------------------------- */
/* Resolution                                                                  */
/* -------------------------------------------------------------------------- */

/**
 * One state's copy as the answer to a **read**, or `null` where it has no read
 * answer (`Copy.read`).
 *
 * The selection W6-I4 asked for, in one place: the read's sentence is the one
 * §11's table states for a read, not the write's with a phrase cut out of it.
 * `detail` survives, because a read sentence may quote the server's own limit
 * (§11 row 25 on a refused export), and so does the rest of the entry — minus
 * the two facts that are a write's by construction: nothing moved behind this
 * screen, and a read is always safe to re-ask.
 */
function readFace(copy: Copy): Copy | null {
  if (copy.read === null) return null;
  return {
    ...copy,
    kind: copy.kind === "unknown" ? "unavailable" : copy.kind,
    message: copy.read.message,
    hint: copy.read.hint ?? null,
    refetch: false,
    retryable: true,
  };
}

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
 *
 * `intent` picks which face of each state the table is read for (`Copy.read`),
 * and `fallback` is what a read calls the thing it could not get where the state
 * it hit has no read answer at all.
 */
function resolve(error: unknown, intent: DeliveryIntent, fallback: string): DeliveryMessage | null {
  if (error === null || error === undefined) return null;
  if (!(error instanceof ApiError)) return deliveryMessage(error, intent, fallback);
  // Raised here, never sent: the shared copy already says so correctly, and it
  // is the one branch that must not be read as a server answer.
  if (wasNotSent(error)) return deliveryMessage(error, intent, fallback);

  /** The §11 state this refusal is, in the vocabulary `intent` allows. */
  const face = (copy: Copy): Copy | null => (intent === "read" ? readFace(copy) : copy);
  /** That state has no read answer: what the surface could not get, and a Retry. */
  const unreadable = (): DeliveryMessage => ({
    kind: "unavailable",
    message: fallback,
    hint: null,
    fields: {},
    refetch: false,
    // A read carries no key, changes nothing, and cannot land twice.
    retryable: true,
  });

  const reason = documentRejectedReason(error);
  if (reason) {
    const copy = face(REJECTED_COPY[reason]);
    if (copy === null) return unreadable();
    const rendered = render(copy, error);
    // `PDF_ACTIVE_CONTENT` carries `details.found`, the key class only (§4.2
    // step 6) — the one piece of the server's finding it is allowed to publish.
    const found = reason === "PDF_ACTIVE_CONTENT" ? detailText(error, "found") : null;
    return found === null ? rendered : { ...rendered, hint: `${rendered.hint ?? ""} Found: ${found}.`.trim() };
  }

  const code = documentErrorCode(error);
  const entry = code === null ? undefined : codeCopy(code);
  if (entry) {
    const copy = face(entry);
    if (copy === null) return unreadable();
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
    const copy = face(byStatus);
    if (copy === null) return unreadable();
    const rendered = render(copy, error);
    /* A 403 is three different facts (rows 5, 6 and 8) and only the server's own
       sentence separates two of them, so it is preferred where there is one —
       and `parseError` only ever fills `message` from the response. */
    if (error.status === 403 && error.message && !/^Request failed with status/.test(error.message)) {
      return { ...rendered, message: error.message };
    }
    return rendered;
  }

  return deliveryMessage(error, intent, fallback);
}

/** One documents refusal as the answer to a **change** — see `resolve`. */
export function documentMessage(error: unknown): DeliveryMessage | null {
  return resolve(error, "write", READ_FAILURE_MESSAGE);
}

/**
 * The same refusal, as the answer to a **read** — the list, the record, the
 * revision history, a single-revision download, a ZIP export.
 *
 * §11's table describes each state by what it did to a *change*, because most of
 * its 33 rows are a write's. A read attempted none, so it is answered from the
 * table's **read** column (`Copy.read`): finding W6-I4 is both screens answering
 * a dropped read with *"it is not known whether this change was saved / Retrying
 * is safe — it will not apply the change twice"*, beside W5 screens that said
 * only that the records could not be had.
 *
 * The first fix instead *subtracted* the claim from the write's sentence, which
 * left whatever the subtraction did not recognise in front of a reader — three
 * upload claims on a forced `GET` (`i4-review2`, Important 1). Each state now
 * states its own read answer, and the ones with none fall back to what this
 * surface could not get. `asReadFailure` stays on top as the guard, not as the
 * classification: it is what catches a state whose read sentence was written
 * carelessly, the branches that are not §11 states at all (a dropped connection,
 * the four refusals this client raises itself), and the server's own per-field
 * messages, which no table here owns.
 *
 * `fallback` is what this surface calls the thing it could not get.
 */
export function documentReadMessage(error: unknown, fallback: string = READ_FAILURE_MESSAGE): DeliveryMessage | null {
  return asReadFailure(resolve(error, "read", fallback), error, fallback);
}

/** What a failed download or export calls itself — see `documentReadMessage`. */
export const DOWNLOAD_FAILURE_MESSAGE = "That download is unavailable right now.";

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
 * Everything else keeps the burial, including the other 403 a write can get —
 * `"Account is disabled"` (§11 row 5), which is about the account rather than
 * the record and is not answered a second time here. "Keeps the burial" is the
 * whole of what happens to it: it carries the generic `HTTP_ERROR`, so
 * `useRefusalHandler` reads it as an ordinary denial and conceals. Nothing signs
 * that session out on this path — only a 401 reconciles — and whether it should
 * be is the session layer's call, not this tab's.
 *
 * **Redundant on a write since Leonardo's ruling, and kept deliberately.** The
 * write hook answers row 8 centrally now (`isWriteRefusal`), ahead of
 * `conceals`, because not burying was only half of what the row needed: the
 * re-read the refusal sets off withdraws the action, which closes the dialog
 * this tab's own notice lives in, so the sentence has to be published where it
 * outlives the control. This function still states the tab's answer to the
 * narrower question, and a narrowing of that central branch must not quietly
 * re-bury the row.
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
  const copy = codeCopy(code);
  if (!copy) return code;
  // Without the ", so nothing was saved" tail: nothing was attempted here.
  return reasonForm(copy.message);
}

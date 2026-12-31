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
import { W6_REASONS } from "../documents/copy";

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
  | "refused";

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

/**
 * One refusal, classified. The 412/428 pair is the important one: both mean the
 * screen is holding a version the server has moved past, so both say the record
 * changed and both ask for a refetch — never a silent overwrite.
 */
export function deliveryMessage(error: unknown): DeliveryMessage | null {
  if (error === null || error === undefined) return null;
  const code = deliveryErrorCode(error);
  const status = error instanceof ApiError ? error.status : 0;
  const serverMessage = error instanceof ApiError ? error.message : "The change could not be saved.";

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
    return {
      kind: "conflict",
      message: code ? reasonText(code) : serverMessage,
      hint: code === "WRITE_CONFLICT_RETRY" || code === "IDEMPOTENCY_IN_PROGRESS" ? "Try again in a moment." : null,
      fields: {},
      refetch: true,
      retryable: code === "WRITE_CONFLICT_RETRY",
    };
  }

  if (status === 422) {
    const fields = fieldErrors(error);
    return {
      kind: "validation",
      message: code ? reasonText(code) : "Some of what was entered could not be saved.",
      hint: Object.keys(fields).length > 0 ? "Check the fields marked below." : null,
      fields,
      refetch: false,
      retryable: false,
    };
  }

  if (status === 413) {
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

  return {
    kind: "refused",
    message: code ? reasonText(code) : serverMessage,
    hint: null,
    fields: {},
    refetch: false,
    retryable: false,
  };
}

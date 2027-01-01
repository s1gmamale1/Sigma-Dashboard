/**
 * ============================================================================
 * LOCAL CONTRACT TYPES — W6 Documents. Replace with generated types.
 * ============================================================================
 *
 * **The documents router is Built**, and so is the contract it publishes:
 * `contracts/openapi.json` carries the document schemas and
 * `contracts/typescript/api.d.ts` the generated aliases for all six principal
 * ones (`DocumentList`, `DocumentRead`, `DocumentWritten`, `DecisionWritten`,
 * `RevisionList`, `RevisionRead`). This module was written before they existed —
 * its header said they did not, which stopped being true during W6 — and it is
 * still what every screen and test reads, so the swap is a change of its own
 * rather than a claim to correct here. Every other delivery type in this app
 * comes from that file by path alias (`@contracts/api`) and is never copied — a
 * field the backend renames is meant to be a frontend type error — so this
 * module is the one deliberate exception, and it is written to be deleted.
 *
 * It mirrors **plan §5.1 exactly**: every field name, type and nullability, in
 * the plan's own order, with nothing added and nothing omitted. The swap is one
 * file: re-export the generated `Schema*` aliases from here under these same
 * names and delete the interfaces below. Nothing outside this module declares a
 * document field, so no screen or test has to change for that to happen.
 *
 * Two deliberate differences from a generated file, both narrowing rather than
 * inventing:
 *
 * 1. `DOCUMENT_ERROR_CODES` below is §11's list as a **runtime** value. The
 *    generated `ActionState.reason` now publishes the W6 codes too, but a
 *    generated union is a type and nothing else, and this area needs the names
 *    at runtime: `documentErrorCode` narrows a wire string against the set built
 *    from it (`documentsApi.ts`), and `DocumentActionState.reason` is typed from
 *    the same list so the two cannot drift.
 * 2. Write bodies type their `revision` as `RevisionOut`, the shape §5.1
 *    guarantees, rather than `RevisionRead`. A write response carries no
 *    authority the screen may act on (§5.0: the body *is* the stored receipt, so
 *    a replay's capabilities are the original write's), and every write here
 *    refetches, so the narrower type is what keeps a screen from reading
 *    `allowed_actions` off one.
 */

/* -------------------------------------------------------------------------- */
/* Shared primitives                                                           */
/* -------------------------------------------------------------------------- */

/** `hydrate.py`'s `UserRef` — Built, unchanged by W6. */
export interface DocumentUserRef {
  user_id: number;
  username: string;
  display_name: string;
}

/**
 * Every refusal code a documents `allowed_actions.reason` or `error.code` can
 * carry, as §11's table publishes them. The W5 members this area can also hit
 * (`VERSION_CONFLICT`, `IF_MATCH_REQUIRED`, the idempotency four,
 * `WRITE_CONFLICT_RETRY`, `VALIDATION_ERROR`) are listed too, because the
 * documents routes answer with those same Built codes.
 */
export const DOCUMENT_ERROR_CODES = [
  /* W6, new `DeliveryErrorCode` members (plan §2.1 item 2) */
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
  /* Built, reused unchanged */
  "IF_MATCH_REQUIRED",
  "IF_MATCH_INVALID",
  "IDEMPOTENCY_KEY_REQUIRED",
  "IDEMPOTENCY_KEY_INVALID",
  "IDEMPOTENCY_KEY_REUSED",
  "IDEMPOTENCY_IN_PROGRESS",
  "VERSION_CONFLICT",
  "VALIDATION_ERROR",
  "WRITE_CONFLICT_RETRY",
  /* The generic states the platform middleware answers with (§11 rows 4–9, 31) */
  "HTTP_ERROR",
  "INTERNAL_ERROR",
] as const;

export type DocumentErrorCode = (typeof DOCUMENT_ERROR_CODES)[number];

/**
 * The `DOCUMENT_REJECTED` reasons — the full set of **11** (§11).
 *
 * `error.details.reason` on a 422 `DOCUMENT_REJECTED`. Row 27 of §11 is not
 * itself a UI state: it expands to exactly these.
 */
export const DOCUMENT_REJECTED_REASONS = [
  "EMPTY_FILE",
  "TYPE_MISMATCH",
  "TEXT_NOT_UTF8",
  "TEXT_CONTAINS_NUL",
  "IMAGE_DECODE_FAILED",
  "IMAGE_TOO_MANY_PIXELS",
  "IMAGE_ANIMATED",
  "PDF_MALFORMED",
  "PDF_ACTIVE_CONTENT",
  "PDF_ENCRYPTED",
  "PDF_UNINSPECTABLE",
] as const;

export type DocumentRejectedReason = (typeof DOCUMENT_REJECTED_REASONS)[number];

/**
 * `ActionState` (§5.1), with the W6 reason vocabulary.
 *
 * `authorized: false` **always** carries `reason: null` — §5.2 states it, so an
 * authority refusal stays indistinguishable from what project authority already
 * says. `eligible: null` means "not decidable at read time".
 */
export interface DocumentActionState {
  authorized: boolean;
  eligible: boolean | null;
  reason: DocumentErrorCode | null;
}

/* -------------------------------------------------------------------------- */
/* §5.2 — the authoritative key maps                                           */
/* -------------------------------------------------------------------------- */

/** `CollectionActions` — both keys always present. */
export interface DocumentCollectionActions {
  "document.create": DocumentActionState;
  "documents.export": DocumentActionState;
}

/** `DocumentActions` — four required keys. */
export interface DocumentActions {
  "document.upload_revision": DocumentActionState;
  "document.archive": DocumentActionState;
  "document.unarchive": DocumentActionState;
  "document.export": DocumentActionState;
}

/** `RevisionActions` — four required keys. */
export interface RevisionActions {
  "revision.download": DocumentActionState;
  "revision.approve": DocumentActionState;
  "revision.reject": DocumentActionState;
  "revision.restore": DocumentActionState;
}

/* -------------------------------------------------------------------------- */
/* §5.1 — published schemas, frozen                                            */
/* -------------------------------------------------------------------------- */

/** Stored *and* published as `approved`/`rejected` — no mapping layer (§3). */
export type DocumentDecision = "approved" | "rejected";

/** `ApprovalOut`. Nothing nullable; an empty note is `""`, never null. */
export interface ApprovalOut {
  id: number;
  revision_id: number;
  decision: DocumentDecision;
  actor: DocumentUserRef;
  note: string;
  created_at: string;
}

/** `RevisionOut`. */
export interface RevisionOut {
  id: number;
  document_id: number;
  revision_no: number;
  /** The **stored** type; an uploaded JPEG reads back `image/png`. */
  content_type: string;
  size_bytes: number;
  /** 64 lowercase hex characters, of the stored bytes. */
  sha256: string;
  /** ≤ 255 bytes, the final stored name (§4.4). */
  original_filename: string;
  /** `""` default, ≤ 2000 bytes. */
  note: string;
  restored_from_revision_id: number | null;
  /** `revision_no == max(revision_no)` — derived, never stored (§3.5). */
  is_latest: boolean;
  created_by: DocumentUserRef;
  created_at: string;
  /** Null when undecided. */
  approval: ApprovalOut | null;
}

/** `RevisionRead(RevisionOut)` — adds `allowed_actions`. */
export interface RevisionRead extends RevisionOut {
  allowed_actions: RevisionActions;
}

/** The decision on the latest revision. */
export type LatestDecision = "none" | "approved" | "rejected";

/** `DocumentOut`. */
export interface DocumentOut {
  id: number;
  project_id: number;
  /** 1–200 characters. */
  title: string;
  /** Null = active. */
  archived_at: string | null;
  /** ≥ 1; the `ETag`/`If-Match` token. */
  version: number;
  latest_revision_no: number;
  revision_count: number;
  /** ≥ 0; on list items **and** detail, so there is one shape. */
  approvals_total: number;
  latest_decision: LatestDecision;
  created_by: DocumentUserRef;
  created_at: string;
  updated_at: string;
  /** Never null — a document always has ≥ 1 revision. */
  latest_revision: RevisionOut;
}

/**
 * `DocumentRead(DocumentOut)` — adds `allowed_actions` and retypes
 * `latest_revision` to `RevisionRead`.
 */
export interface DocumentRead extends Omit<DocumentOut, "latest_revision"> {
  latest_revision: RevisionRead;
  allowed_actions: DocumentActions;
}

/** `DocumentList` — travels in `data`, never `meta`. */
export interface DocumentList {
  items: DocumentRead[];
  total: number;
  allowed_actions: DocumentCollectionActions;
}

/** `RevisionList` — newest first (`revision_no DESC, id DESC`), paginated. */
export interface RevisionList {
  items: RevisionRead[];
  total: number;
}

/* -------------------------------------------------------------------------- */
/* Write bodies (§5.1)                                                         */
/* -------------------------------------------------------------------------- */

/** `POST /documents`, `PUT …/revisions`, `POST …/restore`. */
export interface DocumentWithRevision {
  document: DocumentRead;
  revision: RevisionOut;
}

/** `POST …/revisions/{revision_id}/decision`. */
export interface DocumentWithApproval {
  document: DocumentRead;
  approval: ApprovalOut;
}

/** `POST …/archive` · `/unarchive`. */
export interface DocumentOnly {
  document: DocumentRead;
}

/* -------------------------------------------------------------------------- */
/* §5.0 — `meta.limits`, on the list and the detail read only                  */
/* -------------------------------------------------------------------------- */

/**
 * The **six declared** media types of §4.1 — what a client validates what it is
 * about to send against, not the four stored ones.
 */
export const DECLARED_MEDIA_TYPES = [
  "text/plain",
  "text/markdown",
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/webp",
] as const;

export type DeclaredMediaType = (typeof DECLARED_MEDIA_TYPES)[number];

/** One declared type's caps. `max_pixels` is on the image families only. */
export interface MediaTypeLimit {
  max_bytes: number;
  max_pixels?: number;
}

/**
 * `meta.limits` and its siblings, exactly as §5.0 freezes the shape.
 *
 * `Envelope.meta` is `dict[str, Any]` in the contract, so these get no
 * generated typing even once the routes land — which is why
 * `documentsApi.readLimits` validates the shape at runtime instead of trusting
 * this interface, and why a missing or malformed `meta` simply turns the client
 * pre-checks off. The server is the authority either way.
 */
export interface DocumentLimits {
  limits: Partial<Record<DeclaredMediaType, MediaTypeLimit>>;
  request_max_bytes: number;
  max_revisions_per_document: number;
  max_title_length: number;
  max_note_bytes: number;
}

/* -------------------------------------------------------------------------- */
/* Query parameters (§5.3)                                                     */
/* -------------------------------------------------------------------------- */

/** `order` on `GET /{project_id}/documents`. */
export const DOCUMENT_ORDERS = ["-updated_at", "title", "created_at"] as const;

export type DocumentOrder = (typeof DOCUMENT_ORDERS)[number];

export interface DocumentListParams {
  limit?: number;
  offset?: number;
  include_archived?: boolean;
  order?: DocumentOrder;
}

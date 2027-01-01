/**
 * Synthetic W6 documents payloads, typed from `src/lib/documentTypes.ts`.
 *
 * That module is the local mirror of plan §5.1 marked for replacement by
 * generated contract types, so these fixtures are typed against it rather than
 * written as loose objects: a field the plan renames fails `npm run typecheck`
 * here and at every call site, which is the same guarantee `deliveryFixtures.ts`
 * gets from `@contracts/api`.
 *
 * Nothing in `src/lib` or `src/components` imports this file, so no screen can
 * render an invented document. Every value below is obviously synthetic.
 */
import type {
  ApprovalOut,
  DocumentActions,
  DocumentActionState,
  DocumentCollectionActions,
  DocumentErrorCode,
  DocumentLimits,
  DocumentList,
  DocumentRead,
  DocumentUserRef,
  RevisionActions,
  RevisionList,
  RevisionRead,
} from "../lib/documentTypes";

export function allowedDoc(eligible: boolean | null = true): DocumentActionState {
  return { authorized: true, eligible, reason: null };
}

/** `authorized: false` **always** carries `reason: null` (plan §5.2). */
export function unauthorizedDoc(): DocumentActionState {
  return { authorized: false, eligible: false, reason: null };
}

export function ineligibleDoc(reason: DocumentErrorCode): DocumentActionState {
  return { authorized: true, eligible: false, reason };
}

export function userRef(over: Partial<DocumentUserRef> = {}): DocumentUserRef {
  return { user_id: 7, username: "synth_manager", display_name: "Synthetic Manager", ...over };
}

/** `CollectionActions` — both keys always present. */
export function collectionActions(over: Partial<DocumentCollectionActions> = {}): DocumentCollectionActions {
  return {
    // `document.create`'s eligibility is not decidable at read time: the bytes
    // are the body (§5.2).
    "document.create": allowedDoc(null),
    "documents.export": allowedDoc(),
    ...over,
  };
}

/** `DocumentActions` — four required keys. */
export function documentActions(over: Partial<DocumentActions> = {}): DocumentActions {
  return {
    "document.upload_revision": allowedDoc(null),
    "document.archive": allowedDoc(),
    "document.unarchive": ineligibleDoc("DOCUMENT_NOT_ARCHIVED"),
    "document.export": allowedDoc(),
    ...over,
  };
}

/** `RevisionActions` — four required keys. */
export function revisionActions(over: Partial<RevisionActions> = {}): RevisionActions {
  return {
    "revision.download": allowedDoc(),
    "revision.approve": allowedDoc(),
    "revision.reject": allowedDoc(),
    "revision.restore": ineligibleDoc("REVISION_ALREADY_LATEST"),
    ...over,
  };
}

export function approvalOut(over: Partial<ApprovalOut> = {}): ApprovalOut {
  return {
    id: 501,
    revision_id: 301,
    decision: "approved",
    actor: userRef({ user_id: 9, username: "synth_admin", display_name: "Synthetic Admin" }),
    note: "",
    created_at: "2026-12-20T09:15:00+00:00",
    ...over,
  };
}

export function revisionRead(over: Partial<RevisionRead> = {}): RevisionRead {
  return {
    id: 301,
    document_id: 41,
    revision_no: 3,
    content_type: "application/pdf",
    size_bytes: 1_210_112,
    sha256: "9".repeat(64),
    original_filename: "statement-of-work-v3.pdf",
    note: "",
    restored_from_revision_id: null,
    is_latest: true,
    created_by: userRef(),
    created_at: "2026-12-19T14:02:00+00:00",
    approval: null,
    allowed_actions: revisionActions(),
    ...over,
  };
}

export function documentRead(over: Partial<DocumentRead> = {}): DocumentRead {
  const latest = over.latest_revision ?? revisionRead();
  return {
    id: 41,
    project_id: 12,
    title: "Statement of work",
    archived_at: null,
    version: 4,
    latest_revision_no: latest.revision_no,
    revision_count: 3,
    approvals_total: 1,
    latest_decision: "none",
    created_by: userRef(),
    created_at: "2026-12-01T08:00:00+00:00",
    updated_at: "2026-12-19T14:02:00+00:00",
    ...over,
    latest_revision: latest,
    allowed_actions: over.allowed_actions ?? documentActions(),
  };
}

export function documentList(over: Partial<DocumentList> = {}): DocumentList {
  const items = over.items ?? [documentRead()];
  return {
    items,
    total: over.total ?? items.length,
    allowed_actions: over.allowed_actions ?? collectionActions(),
  };
}

export function revisionList(over: Partial<RevisionList> = {}): RevisionList {
  /* Newest first — `revision_no DESC, id DESC` is the server's order (§5.3) and
     these fixtures hold it, so a screen that re-sorts would have no effect and
     one that reverses it would be visible. */
  const items =
    over.items ??
    [
      revisionRead(),
      revisionRead({
        id: 300,
        revision_no: 2,
        is_latest: false,
        original_filename: "statement-of-work-v2.pdf",
        note: "Second pass after the scope review.",
        sha256: "8".repeat(64),
        approval: approvalOut({ id: 500, revision_id: 300, decision: "rejected", note: "Payment terms are wrong." }),
        allowed_actions: revisionActions({
          "revision.approve": ineligibleDoc("REVISION_NOT_LATEST"),
          "revision.reject": ineligibleDoc("REVISION_NOT_LATEST"),
          "revision.restore": allowedDoc(),
        }),
      }),
      revisionRead({
        id: 299,
        revision_no: 1,
        is_latest: false,
        original_filename: "statement-of-work.pdf",
        note: "",
        sha256: "7".repeat(64),
        approval: null,
        allowed_actions: revisionActions({
          "revision.approve": ineligibleDoc("REVISION_NOT_LATEST"),
          "revision.reject": ineligibleDoc("REVISION_NOT_LATEST"),
          "revision.restore": allowedDoc(),
        }),
      }),
    ];
  return { items, total: over.total ?? items.length };
}

/**
 * `meta.limits` exactly as §5.0 freezes the shape — the six **declared** types,
 * `max_pixels` on the image families only.
 */
export function documentMeta(over: Partial<DocumentLimits> = {}): Record<string, unknown> {
  const limits: DocumentLimits = {
    limits: {
      "text/plain": { max_bytes: 1_048_576 },
      "text/markdown": { max_bytes: 1_048_576 },
      "application/pdf": { max_bytes: 20_971_520 },
      "image/png": { max_bytes: 10_485_760, max_pixels: 16_000_000 },
      "image/jpeg": { max_bytes: 10_485_760, max_pixels: 16_000_000 },
      "image/webp": { max_bytes: 10_485_760, max_pixels: 16_000_000 },
    },
    request_max_bytes: 21_037_056,
    max_revisions_per_document: 500,
    max_title_length: 200,
    max_note_bytes: 2000,
    ...over,
  };
  return { ...limits } as unknown as Record<string, unknown>;
}

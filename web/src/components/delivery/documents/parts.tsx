/**
 * The pieces the two documents screens share.
 *
 * Nothing here derives a fact. Every chip, count and byte figure traces to one
 * field of plan §5.1 — `latest_decision`, `archived_at`, `is_latest`,
 * `revision_count`, `approvals_total`, `size_bytes` — and where a number needs
 * context to mean anything it is printed with the whole it is part of ("r3 of
 * 3", "3 revisions · 2 decided"), never as a bare count or a percentage.
 *
 * `original_filename` is **escaped text** (decision D8): it goes through JSX as
 * a string and is never a link target, a path, an `href`, a `title` that a
 * reader could mistake for one, or markup.
 */
import type { ReactNode } from "react";

import { byteSize, exactBytes } from "../../../lib/documentsApi";
import type { ApprovalOut, DocumentRead, LatestDecision, RevisionOut } from "../../../lib/documentTypes";
import { formatTimestamp } from "../../w3/primitives";
import { countLabel } from "../shared";

/* -------------------------------------------------------------------------- */
/* Decision and archive state                                                  */
/* -------------------------------------------------------------------------- */

/**
 * The decision on the latest revision, with the revision it is about.
 *
 * "Approved" alone is a claim about the document; `latest_decision` is a claim
 * about one revision, and the two differ the moment somebody uploads another
 * one. So the revision number travels with the word.
 */
export function DecisionChip({ decision, revisionNo }: { decision: LatestDecision; revisionNo: number }) {
  if (decision === "none") {
    return <span className="chip">Awaiting decision</span>;
  }
  return (
    <span className={`chip ${decision === "approved" ? "chip--ok" : "chip--err"}`}>
      {decision === "approved" ? "Approved" : "Rejected"} · r{revisionNo}
    </span>
  );
}

/** `archived_at` is the whole flag (§9): null is active. */
export function ArchivedChip({ archivedAt }: { archivedAt: string | null }) {
  if (archivedAt === null) return null;
  return <span className="chip chip--open">Archived {formatTimestamp(archivedAt)}</span>;
}

/* -------------------------------------------------------------------------- */
/* The stored file                                                             */
/* -------------------------------------------------------------------------- */

/**
 * What was stored, as three facts: the stored name, the **stored** media type
 * (an uploaded JPEG reads back `image/png`, §5.1) and the size.
 *
 * The size is printed rounded *and* exact, because `size_bytes` is a field and
 * every cap in §11 is a binary multiple of it: "1.2 MiB" is what makes a list
 * scannable and "1,210,112 bytes" is what makes it checkable against the limit
 * the server published.
 */
export function StoredFile({ revision, compact = false }: { revision: RevisionOut; compact?: boolean }) {
  return (
    <span className="docs-file">
      {/* D8: text, not a link and not a path. */}
      <span className="docs-file__name">{revision.original_filename}</span>
      <span className="docs-file__meta support">
        {revision.content_type} · {byteSize(revision.size_bytes)}
        {compact ? null : <> · {exactBytes(revision.size_bytes)}</>}
      </span>
    </span>
  );
}

/** The digest, in full. A truncated hash is not a hash anybody can check. */
export function Sha256({ value }: { value: string }) {
  return (
    <p className="docs-sha support">
      <span className="docs-sha__label">sha256</span> <span className="docs-sha__value">{value}</span>
    </p>
  );
}

/* -------------------------------------------------------------------------- */
/* Counts, with the whole they are part of                                     */
/* -------------------------------------------------------------------------- */

/** "r3 of 3" — `latest_revision_no` against `revision_count`. */
export function latestRevisionText(document: DocumentRead): string {
  return `r${document.latest_revision_no} of ${document.revision_count}`;
}

/** "3 revisions · 2 decided" — both server fields, neither derived. */
export function historyText(document: DocumentRead): string {
  return `${countLabel(document.revision_count, "revision")} · ${document.approvals_total} decided`;
}

/* -------------------------------------------------------------------------- */
/* An approval, in words                                                       */
/* -------------------------------------------------------------------------- */

/**
 * One decision: who, when, and the note — which is `""` when there is none
 * (§5.1: nothing is omitted when empty), so the sentence says "no note" rather
 * than trailing off.
 */
export function ApprovalLine({ approval }: { approval: ApprovalOut }) {
  return (
    <p className="docs-approval support">
      {approval.decision === "approved" ? "Approved" : "Rejected"} by {approval.actor.display_name},{" "}
      {formatTimestamp(approval.created_at)}
      {approval.note === "" ? " — no note." : ": "}
      {approval.note === "" ? null : <span className="docs-approval__note">{approval.note}</span>}
    </p>
  );
}

/* -------------------------------------------------------------------------- */
/* Layout                                                                      */
/* -------------------------------------------------------------------------- */

/** One label and its value, on the documents facts grid. */
export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="delivery-fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

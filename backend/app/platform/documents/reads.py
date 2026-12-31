"""Assembling the published read models from rows, in a fixed number of statements.

The W5 rule, unchanged: fetch the page with one indexed query, then resolve everything
the page references from **batch lookups keyed on the ids present in that page**, and
issue every one of them **unconditionally** — even for an empty page. A lookup that
skips itself when a page happens to carry no approvals would make the statement count
depend on the page's *contents* instead of on the code, and the "identical count at page
size 1 and 100" assertion would stop meaning anything.

No lazy relationship is declared on any document model (none is declared on any delivery
model either), so an N+1 is not reachable from a serializer by accident.

Derived, never stored (§3.5): `is_latest`, `latest_decision` and whether a decision has
been superseded all come from `MAX(revision_no)` per document. That is what keeps all
three child tables append-only — nothing is rewritten when a new revision lands.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ...models import (
    DeliveryDocument,
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
)
from ..delivery.authority import Actor, auth_only, full
from ..delivery.hydrate import user_refs
from ..delivery.schemas import ActionState, UserRef
from . import authority as authz
from .schemas import (
    ApprovalOut,
    CollectionActions,
    DocumentActions,
    DocumentRead,
    RevisionActions,
    RevisionRead,
)

#: A reference to an account the API no longer has a row for. Users are hard-deleted,
#: but `_HISTORY_REFERENCES` (§3.6) refuses to delete an account any document history
#: names, so this is unreachable through the API — it exists so a serializer cannot be
#: the thing that raises when a database is in a state the API would not have produced.
_UNKNOWN_USER = UserRef(user_id=0, username="unknown", display_name="Unknown")


def partly(allowed: bool, reason: str | None) -> ActionState:
    """The third capability shape, beside `auth_only` and `full` (`delivery/authority.py`).

    `full` answers `eligible: true` when its predicate finds no refusal; `auth_only` answers
    `eligible: null` always. `document.upload_revision` is neither: the document can refuse
    an upload **regardless of the body** (archived, or already at the revision cap), and
    when it does not, the bytes are still the only judge. So a refusal publishes
    `{authorized: true, eligible: false, reason: <code>}` — exactly the code the write
    answers with — and its absence stays `eligible: null`, never `true`, because a read
    cannot promise that a body it has not seen will be accepted.

    `authorized: false` keeps `{false, null, null}` like every other key: an unauthorized
    action never carries a reason (§5.2).

    It lives here rather than in `delivery/authority.py` because no delivery capability has
    this shape; the two it builds on are imported from there unchanged.
    """
    if not allowed:
        return ActionState(authorized=False, eligible=None, reason=None)
    if reason is None:
        return ActionState(authorized=True, eligible=None, reason=None)
    return ActionState(authorized=True, eligible=False, reason=reason)


@dataclass(frozen=True)
class DocumentAggregates:
    """The per-document rollup every document shape needs (§5.1)."""

    latest_revision_no: int
    revision_count: int
    stored_bytes: int
    approvals_total: int


def _aggregate(db: Session, document_ids: Sequence[int]) -> dict[int, DocumentAggregates]:
    """`MAX(revision_no)`, `COUNT(*)` and `SUM(size_bytes)` per document. One query."""
    rows = db.execute(
        select(
            DeliveryDocumentRevision.document_id,
            func.max(DeliveryDocumentRevision.revision_no),
            func.count(),
            func.coalesce(func.sum(DeliveryDocumentRevision.size_bytes), 0),
        )
        .where(DeliveryDocumentRevision.document_id.in_(document_ids))
        .group_by(DeliveryDocumentRevision.document_id)
    ).all()
    return {
        row[0]: DocumentAggregates(
            latest_revision_no=int(row[1] or 0),
            revision_count=int(row[2] or 0),
            stored_bytes=int(row[3] or 0),
            approvals_total=0,
        )
        for row in rows
    }


def _approval_totals(db: Session, document_ids: Sequence[int]) -> dict[int, int]:
    """"Every decision on this document" as one indexed query, joined through revisions.

    There is no denormalized `document_id` on the approvals table (Donatello's
    position), so the join rides `ix_delivery_document_revisions_document`.
    """
    rows = db.execute(
        select(DeliveryDocumentRevision.document_id, func.count())
        .join(
            DeliveryDocumentApproval,
            DeliveryDocumentApproval.revision_id == DeliveryDocumentRevision.id,
        )
        .where(DeliveryDocumentRevision.document_id.in_(document_ids))
        .group_by(DeliveryDocumentRevision.document_id)
    ).all()
    return {row[0]: int(row[1] or 0) for row in rows}


def _latest_revisions(
    db: Session, wanted: Sequence[tuple[int, int]]
) -> dict[int, DeliveryDocumentRevision]:
    """The revision row for each `(document_id, revision_no)` pair. One query.

    An `OR` of equality pairs rather than a row-value `IN`: `tuple_(...).in_(...)` needs
    SQLite 3.15+ row values and compiles differently on the two engines, and the page is
    capped at 100 documents, so 100 `AND` pairs is a bounded, portable predicate.
    """
    if not wanted:
        # Still issued, with a predicate that matches nothing, so the statement count
        # does not depend on whether the page was empty.
        wanted = ((0, 0),)
    rows = db.scalars(
        select(DeliveryDocumentRevision).where(
            or_(
                *[
                    and_(
                        DeliveryDocumentRevision.document_id == document_id,
                        DeliveryDocumentRevision.revision_no == revision_no,
                    )
                    for document_id, revision_no in wanted
                ]
            )
        )
    ).all()
    return {row.document_id: row for row in rows}


def _approvals_for(
    db: Session, revision_ids: Iterable[int]
) -> dict[int, DeliveryDocumentApproval]:
    """`{revision_id: approval}` for the revisions on this page. One query, always."""
    rows = db.scalars(
        select(DeliveryDocumentApproval).where(
            DeliveryDocumentApproval.revision_id.in_(sorted(set(revision_ids)))
        )
    ).all()
    return {row.revision_id: row for row in rows}


def project_export_facts(db: Session, project_id: int) -> authz.ExportFacts:
    """Documents, revisions and stored bytes for a whole project. One query.

    Issued unconditionally on both reads that publish `documents.export`, because the
    collection capability has to be present even when the page is empty — and an empty
    page is exactly the caller who most needs to know the export is `EXPORT_EMPTY`.
    """
    row = db.execute(
        select(
            func.count(func.distinct(DeliveryDocument.id)),
            func.count(DeliveryDocumentRevision.id),
            func.coalesce(func.sum(DeliveryDocumentRevision.size_bytes), 0),
        )
        .select_from(DeliveryDocument)
        .outerjoin(
            DeliveryDocumentRevision,
            DeliveryDocumentRevision.document_id == DeliveryDocument.id,
        )
        .where(DeliveryDocument.project_id == project_id)
    ).one()
    return authz.ExportFacts(
        document_count=int(row[0] or 0),
        revision_count=int(row[1] or 0),
        stored_bytes=int(row[2] or 0),
    )


def document_facts(aggregates: DocumentAggregates, document: DeliveryDocument) -> authz.DocumentFacts:
    return authz.DocumentFacts(
        archived=document.archived_at is not None,
        latest_revision_no=aggregates.latest_revision_no,
        revision_count=aggregates.revision_count,
    )


def revision_facts(
    revision: DeliveryDocumentRevision, approval: DeliveryDocumentApproval | None
) -> authz.RevisionFacts:
    return authz.RevisionFacts(
        revision_no=revision.revision_no,
        created_by_user_id=revision.created_by_user_id,
        decided=approval is not None,
    )


# --------------------------------------------------------------------------- #
# Capability maps. The one place the two predicate families are combined — into a
# *response*, never into a decision (§5.2).
# --------------------------------------------------------------------------- #


def collection_actions(
    actor: Actor, authority: str, export: authz.ExportFacts
) -> CollectionActions:
    may_write = authz.authorize_document_write(actor, authority)
    may_read = authz.authorize_document_read(authority)
    return CollectionActions(
        document_create=auth_only(may_write),
        documents_export=full(may_read, authz.eligible_export(export)),
    )


def document_actions(
    actor: Actor,
    authority: str,
    facts: authz.DocumentFacts,
    export: authz.ExportFacts,
) -> DocumentActions:
    may_write = authz.authorize_document_write(actor, authority)
    may_read = authz.authorize_document_read(authority)
    return DocumentActions(
        # Partly decidable: the two refusals below hold whatever the body is, so a read can
        # and must publish them; anything else is left to the bytes (`eligible: null`).
        document_upload_revision=partly(may_write, authz.eligible_upload_revision(facts)),
        document_archive=full(may_write, authz.eligible_document_archive(facts)),
        document_unarchive=full(may_write, authz.eligible_document_unarchive(facts)),
        document_export=full(may_read, authz.eligible_export(export)),
    )


def revision_actions(
    actor: Actor,
    authority: str,
    document: authz.DocumentFacts,
    revision: authz.RevisionFacts,
    *,
    human_session: bool,
) -> RevisionActions:
    """`human_session` is **authentication, not authority** (§5.5), and it is the first
    thing the decision route checks — so a capability that left it out advertised a write
    that necessarily answers 403 `APPROVAL_REQUIRES_HUMAN_SESSION` (I7).

    It gates `authorized`, never `eligible`: `full` gives an unauthorized action
    `reason: null`, which is exactly right here, because publishing *why* would tell a
    bearer-holding stranger and a bearer-holding manager apart — the one thing §5.5's
    ordering exists to prevent.
    """
    may_write = authz.authorize_document_write(actor, authority)
    may_read = authz.authorize_document_read(authority)
    may_decide = may_write and human_session
    decision = authz.eligible_revision_decision(actor, document, revision)
    return RevisionActions(
        revision_download=full(may_read, authz.eligible_revision_download(document)),
        # Approve and reject share one eligibility and one precedence; two keys exist
        # because a screen renders two controls, not because the rules differ.
        revision_approve=full(may_decide, decision),
        revision_reject=full(may_decide, decision),
        revision_restore=full(may_write, authz.eligible_revision_restore(document, revision)),
    )


# --------------------------------------------------------------------------- #
# Serialization
# --------------------------------------------------------------------------- #


def _approval_out(
    approval: DeliveryDocumentApproval | None, users: dict[int, UserRef]
) -> ApprovalOut | None:
    if approval is None:
        return None
    return ApprovalOut(
        id=approval.id,
        revision_id=approval.revision_id,
        decision=approval.decision,
        actor=users.get(approval.actor_user_id, _UNKNOWN_USER),
        note=approval.note,
        created_at=approval.created_at,
    )


def _revision_read(
    revision: DeliveryDocumentRevision,
    *,
    approval: DeliveryDocumentApproval | None,
    users: dict[int, UserRef],
    actor: Actor,
    authority: str,
    document: authz.DocumentFacts,
    human_session: bool,
) -> RevisionRead:
    return RevisionRead(
        id=revision.id,
        document_id=revision.document_id,
        revision_no=revision.revision_no,
        content_type=revision.content_type,
        size_bytes=revision.size_bytes,
        sha256=revision.sha256,
        original_filename=revision.original_filename,
        note=revision.note,
        restored_from_revision_id=revision.restored_from_revision_id,
        is_latest=revision.revision_no == document.latest_revision_no,
        created_by=users.get(revision.created_by_user_id, _UNKNOWN_USER),
        created_at=revision.created_at,
        approval=_approval_out(approval, users),
        allowed_actions=revision_actions(
            actor,
            authority,
            document,
            revision_facts(revision, approval),
            human_session=human_session,
        ),
    )


def load_documents(
    db: Session,
    documents: Sequence[DeliveryDocument],
    *,
    actor: Actor,
    authority: str,
    human_session: bool,
) -> list[DocumentRead]:
    """One page of documents, fully hydrated, in a fixed five statements.

    `_aggregate`, `_approval_totals`, `_latest_revisions`, `_approvals_for` and the one
    `user_refs` batch — issued in that order and always issued, whatever the page holds.
    """
    document_ids = [document.id for document in documents]
    aggregates = _aggregate(db, document_ids)
    totals = _approval_totals(db, document_ids)
    wanted = [
        (document.id, aggregates[document.id].latest_revision_no)
        for document in documents
        if document.id in aggregates
    ]
    latest = _latest_revisions(db, wanted)
    approvals = _approvals_for(db, [row.id for row in latest.values()])
    users = user_refs(
        db,
        [document.created_by_user_id for document in documents]
        + [row.created_by_user_id for row in latest.values()]
        + [row.actor_user_id for row in approvals.values()],
    )

    built: list[DocumentRead] = []
    for document in documents:
        rollup = aggregates.get(document.id)
        revision = latest.get(document.id)
        if rollup is None or revision is None:
            # A document with no revision cannot be produced by this API — the create
            # route inserts the first revision in the same transaction — so this is a
            # corrupted aggregate, which §3.3 answers as a system fault, not a 404.
            raise RuntimeError(f"document {document.id} has no revisions; the aggregate is incomplete")
        facts = authz.DocumentFacts(
            archived=document.archived_at is not None,
            latest_revision_no=rollup.latest_revision_no,
            revision_count=rollup.revision_count,
        )
        approval = approvals.get(revision.id)
        built.append(
            DocumentRead(
                id=document.id,
                project_id=document.project_id,
                title=document.title,
                archived_at=document.archived_at,
                version=document.version,
                latest_revision_no=rollup.latest_revision_no,
                revision_count=rollup.revision_count,
                approvals_total=totals.get(document.id, 0),
                latest_decision=approval.decision if approval is not None else "none",
                created_by=users.get(document.created_by_user_id, _UNKNOWN_USER),
                created_at=document.created_at,
                updated_at=document.updated_at,
                latest_revision=_revision_read(
                    revision,
                    approval=approval,
                    users=users,
                    actor=actor,
                    authority=authority,
                    document=facts,
                    human_session=human_session,
                ),
                allowed_actions=document_actions(
                    actor,
                    authority,
                    facts,
                    authz.ExportFacts(
                        document_count=1,
                        revision_count=rollup.revision_count,
                        stored_bytes=rollup.stored_bytes,
                    ),
                ),
            )
        )
    return built


def load_revisions(
    db: Session,
    revisions: Sequence[DeliveryDocumentRevision],
    *,
    actor: Actor,
    authority: str,
    document: authz.DocumentFacts,
    human_session: bool,
) -> list[RevisionRead]:
    """One page of revisions, in a fixed two statements plus the user batch."""
    approvals = _approvals_for(db, [revision.id for revision in revisions])
    users = user_refs(
        db,
        [revision.created_by_user_id for revision in revisions]
        + [row.actor_user_id for row in approvals.values()],
    )
    return [
        _revision_read(
            revision,
            approval=approvals.get(revision.id),
            users=users,
            actor=actor,
            authority=authority,
            document=document,
            human_session=human_session,
        )
        for revision in revisions
    ]


def aggregates_for(db: Session, document: DeliveryDocument) -> DocumentAggregates:
    """One document's rollup, for the write path and the revision list."""
    rollup = _aggregate(db, [document.id]).get(document.id)
    totals = _approval_totals(db, [document.id])
    if rollup is None:
        raise RuntimeError(
            f"document {document.id} has no revisions; the aggregate is incomplete"
        )
    return DocumentAggregates(
        latest_revision_no=rollup.latest_revision_no,
        revision_count=rollup.revision_count,
        stored_bytes=rollup.stored_bytes,
        approvals_total=totals.get(document.id, 0),
    )


__all__ = [
    "DocumentAggregates",
    "aggregates_for",
    "collection_actions",
    "document_actions",
    "document_facts",
    "load_documents",
    "load_revisions",
    "project_export_facts",
    "revision_actions",
    "revision_facts",
]

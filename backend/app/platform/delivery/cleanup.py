"""What legacy `delete_user` has to know about delivery (§2.0).

Users are **hard-deleted** by `DELETE /api/v1/users/{user_id}`, and SQLite enforces
no foreign keys here, so `ON DELETE RESTRICT` on the historical person references
blocks nothing on SQLite and surfaces as a 500 on PG17. Both engines therefore need
an application-level check, and it has to run *inside* the serialized transaction:
a check made before the locks reads "no delivery history", a concurrent delivery
write commits one, and the delete then proceeds on a stale answer.
"""

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ...models import (
    AuditLog,
    DeliveryDocument,
    DeliveryDocumentApproval,
    DeliveryDocumentRevision,
    DeliveryProject,
    DeliveryProjectIcon,
    DeliveryProjectMember,
    DeliveryRepoLink,
    DeliveryScopeBaseline,
    DeliveryScopeEvent,
    DeliveryTask,
    IdempotencyRecord,
)


class MembershipSetChanged(Exception):
    """A membership appeared on a project that was not in the locked set.

    Locking a set enumerated before the locks were held is only safe if a changed
    set is *detected*; the caller rolls back and retries rather than proceeding.
    """


#: Every historical person reference that must not be erasable or silently
#: re-pointed. `delivery_scope_baselines.created_by_user_id` is in here on purpose:
#: it is the reference most easily forgotten.
_HISTORY_REFERENCES = (
    ("delivery_project.created_by_user_id", DeliveryProject, DeliveryProject.created_by_user_id),
    ("delivery_task.assignee_user_id", DeliveryTask, DeliveryTask.assignee_user_id),
    ("delivery_task.submitted_by_user_id", DeliveryTask, DeliveryTask.submitted_by_user_id),
    ("delivery_task.accepted_by_user_id", DeliveryTask, DeliveryTask.accepted_by_user_id),
    ("delivery_repo_link.reserved_by_user_id", DeliveryRepoLink, DeliveryRepoLink.reserved_by_user_id),
    (
        "delivery_scope_baseline.created_by_user_id",
        DeliveryScopeBaseline,
        DeliveryScopeBaseline.created_by_user_id,
    ),
    ("delivery_scope_event.actor_user_id", DeliveryScopeEvent, DeliveryScopeEvent.actor_user_id),
    (
        "delivery_project_icon.uploaded_by_user_id",
        DeliveryProjectIcon,
        DeliveryProjectIcon.uploaded_by_user_id,
    ),
    # W6 §3.6. Document custody is history: who put a file here, who put each
    # revision here and who decided it. `ON DELETE RESTRICT` covers PostgreSQL and
    # nothing at all on SQLite (`models.py` — SQLite enforces no FKs here), so
    # without these three entries SQLite user-deletion protection for document
    # history does not exist. `cleanup_user_delivery_rows` is deliberately *not*
    # extended: none of this is a membership, a replayable key or a nullable
    # attribution, and nulling any of it would be the erasure RESTRICT prevents.
    (
        "delivery_document.created_by_user_id",
        DeliveryDocument,
        DeliveryDocument.created_by_user_id,
    ),
    (
        "delivery_document_revision.created_by_user_id",
        DeliveryDocumentRevision,
        DeliveryDocumentRevision.created_by_user_id,
    ),
    (
        "delivery_document_approval.actor_user_id",
        DeliveryDocumentApproval,
        DeliveryDocumentApproval.actor_user_id,
    ),
)


def delivery_history_references(db: Session, user_id: int) -> list[str]:
    """Which history columns still name this account, as `table.column` strings."""
    found = []
    for label, model, column in _HISTORY_REFERENCES:
        # Existence, not identity: `model.id` does not exist on every delivery table
        # (`delivery_project_icons` is keyed by `project_id`), and the referencing
        # column is never NULL in a row the `== user_id` filter matched.
        if db.scalar(select(column).select_from(model).where(column == user_id).limit(1)) is not None:
            found.append(label)
    return found


def membership_project_ids(db: Session, user_id: int) -> list[int]:
    """Projects this account holds a membership on, ascending — the lock order."""
    return sorted(
        db.scalars(
            select(DeliveryProjectMember.project_id).where(DeliveryProjectMember.user_id == user_id)
        ).all()
    )


def projects_left_managerless(db: Session, user_id: int) -> list[int]:
    """Projects whose only remaining manager is this account.

    A user with no delivery *history* can still be a project's sole manager, and the
    membership cleanup below would strip the project of management silently — which
    is exactly the guard `DELETE /members/{id}` enforces, so the delete carries it too.
    """
    held = db.scalars(
        select(DeliveryProjectMember.project_id).where(
            DeliveryProjectMember.user_id == user_id, DeliveryProjectMember.kind == "manager"
        )
    ).all()
    orphaned = []
    for project_id in sorted(held):
        managers = (
            db.scalar(
                select(func.count())
                .select_from(DeliveryProjectMember)
                .where(
                    DeliveryProjectMember.project_id == project_id,
                    DeliveryProjectMember.kind == "manager",
                )
            )
            or 0
        )
        if managers <= 1:
            orphaned.append(project_id)
    return orphaned


def cleanup_user_delivery_rows(db: Session, user_id: int) -> dict[str, int]:
    """Explicit cleanup, in the delete's own transaction.

    A reused SQLite id must inherit no membership, no replayable idempotency key and
    no attributed audit row — the same reasoning, and the same shape, as the existing
    `auth_sessions` delete.
    """
    memberships = db.execute(
        delete(DeliveryProjectMember).where(DeliveryProjectMember.user_id == user_id)
    ).rowcount
    keys = db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == user_id)).rowcount
    added_by = db.execute(
        update(DeliveryProjectMember)
        .where(DeliveryProjectMember.added_by_user_id == user_id)
        .values(added_by_user_id=None)
    ).rowcount
    audited = db.execute(
        update(AuditLog).where(AuditLog.actor_user_id == user_id).values(actor_user_id=None)
    ).rowcount
    return {
        "memberships_deleted": memberships or 0,
        "idempotency_keys_deleted": keys or 0,
        "added_by_nulled": added_by or 0,
        "audit_actor_nulled": audited or 0,
    }


__all__ = [
    "MembershipSetChanged",
    "cleanup_user_delivery_rows",
    "delivery_history_references",
    "membership_project_ids",
    "projects_left_managerless",
]

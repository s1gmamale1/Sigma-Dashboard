"""Batched reference hydration for the W5 read models (plan §3.0).

The one pattern used everywhere: fetch the page with one indexed query, then resolve
every `*_user_id` and `milestone_id` on that page from **at most two batch lookups**
keyed on the ids present in the page. No lazy relationship is declared on any delivery
model — the W4 models deliberately declare none, and adding one would make an N+1
reachable from any later serializer.

Both helpers issue their statement **unconditionally**, even for an empty id set. That
is deliberate: the §9.7 budget asserts the statement count is *identical* at page size 1
and page size 100, and a lookup that skips itself when a page happens to carry no
assignee or no milestone would make the count depend on the page's contents instead of
on the code.
"""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import DeliveryMilestone, DeliveryTask, User
from . import authority as authz
from .schemas import MilestoneRef, TaskActions, TaskOut, TaskRefs, UserRef


def task_actions(actor: authz.Actor, authority: str, facts: authz.TaskFacts) -> TaskActions:
    """The six task capabilities (plan §6.1). `task.update` is authorization-only — which
    edit, and to what value, is in the body — and the other five are decided from four
    columns on the row the page already fetched, so none of them costs a query."""
    may_update = authz.authorize_task_update(actor, authority, facts)
    may_submit = authz.authorize_task_submit(actor, authority, facts)
    may_manage = authz.authorize_project_write(actor, authority)
    return TaskActions(
        task_update=authz.auth_only(may_update),
        task_submit=authz.full(may_submit, authz.eligible_task_submit(facts)),
        task_accept=authz.full(may_manage, authz.eligible_task_accept(actor, facts)),
        task_reopen=authz.full(may_manage, authz.eligible_task_reopen(facts)),
        task_commit=authz.full(may_manage, authz.eligible_task_commit(facts)),
        task_uncommit=authz.full(may_manage, authz.eligible_task_uncommit(facts)),
    )


def _ids(values: Iterable[int | None]) -> list[int]:
    return sorted({value for value in values if value is not None})


def user_refs(db: Session, user_ids: Iterable[int | None]) -> dict[int, UserRef]:
    """`{user_id: UserRef}` for the page's distinct user ids. One query, always.

    Only `username` and `display_name` leave the row — the same allowlist discipline
    `read_routes._USER_FIELDS` applies, never `password_hash`, `must_change_password`
    or any session column.
    """
    rows = db.execute(
        select(User.id, User.username, User.display_name).where(User.id.in_(_ids(user_ids)))
    ).all()
    return {
        row[0]: UserRef(user_id=row[0], username=row[1], display_name=row[2]) for row in rows
    }


def milestone_refs(
    db: Session, milestone_ids: Iterable[int | None], *, project_id: int | None = None
) -> dict[int, MilestoneRef]:
    """`{milestone_id: MilestoneRef}` for the page's distinct milestone ids. One query.

    `project_id` scopes the lookup for a project-scoped read, which is what makes it
    hit `uq_delivery_milestone_id_project`. The cross-project Reviews queue passes
    `None`: its ids come from tasks the queue's own authority predicate already
    admitted, so re-scoping them per project would need one query per project.
    """
    conditions = [DeliveryMilestone.id.in_(_ids(milestone_ids))]
    if project_id is not None:
        conditions.append(DeliveryMilestone.project_id == project_id)
    rows = db.execute(
        select(DeliveryMilestone.id, DeliveryMilestone.title).where(*conditions)
    ).all()
    return {row[0]: MilestoneRef(id=row[0], title=row[1]) for row in rows}


def task_refs(
    db: Session,
    tasks: list[DeliveryTask],
    *,
    project_id: int | None = None,
    actor: authz.Actor,
    authority: str,
) -> list[TaskRefs]:
    """One page of tasks with `assignee`, `submitted_by`, `accepted_by` and `milestone`
    resolved. Two lookups for the whole page — at most `3 x limit` distinct user ids and
    `limit` milestone ids — never one per row."""
    users = user_refs(
        db,
        [task.assignee_user_id for task in tasks]
        + [task.submitted_by_user_id for task in tasks]
        + [task.accepted_by_user_id for task in tasks],
    )
    milestones = milestone_refs(
        db, [task.milestone_id for task in tasks], project_id=project_id
    )
    built = []
    for task in tasks:
        facts = authz.task_facts(task)
        built.append(
            TaskRefs(
                **TaskOut.model_validate(task).model_dump(),
                assignee=users.get(task.assignee_user_id),
                submitted_by=users.get(task.submitted_by_user_id),
                accepted_by=users.get(task.accepted_by_user_id),
                milestone=milestones.get(task.milestone_id),
                allowed_actions=task_actions(actor, authority, facts),
                allowed_status_targets=authz.allowed_status_targets(actor, authority, facts),
                editable_fields=authz.editable_fields(actor, authority, facts),
            )
        )
    return built

"""Delivery stage 2: tasks, acceptance, scope, progress, repo links, activity (§5–§6).

Every guard that can be a predicate *is* one (§3.3, §3.4): the self-acceptance
refusal, the status gate and the committed gate live inside the conditional UPDATE,
so no interleaving can produce a row that violates them. Everything a predicate
cannot express is a service-layer check taken after the project write lock (§3.5),
never a driver error. Scope events and audit rows are written in the same
transaction as the effect they describe.
"""

import json
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ...db import get_db, utc_now
from ...models import (
    DELIVERY_TASK_STATUSES,
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryRepoLink,
    DeliveryScopeBaseline,
    DeliveryScopeEvent,
    DeliveryTask,
    User,
)
from ...permissions import require_area
from ..ids import MAX_PLATFORM_ID, MAX_PLATFORM_OFFSET, MIN_PLATFORM_ID, BoundedIdRoute
from ...routes import ok
from ...schemas import Envelope
from .routes import write_envelope
from .concurrency import (
    ETAG_HEADER,
    require_current_version,
    project_authority_only,
    WriteContext,
    audit,
    etag,
    not_found,
    parse_if_match,
    require_readable_project,
    run_write,
    versioned_delete,
    versioned_update,
)
from . import authority as authz
from .errors import DeliveryError
from .hydrate import task_refs, user_refs
from .schemas import (
    MANAGER_ONLY_TASK_FIELDS,
    MAX_TASK_WEIGHT,
    ActivityList,
    BaselineCreated,
    BaselineOut,
    DeletedOut,
    MilestoneProgress,
    NoteBody,
    OptionalReasonBody,
    ProgressBaseline,
    ProgressOut,
    ProjectOut,
    Ratio,
    ReasonBody,
    ReopenedTask,
    Reopens,
    RepoLinkCreate,
    RepoLinkOut,
    ScopeChanges,
    ScopeDelta,
    AcceptedTrendPoint,
    ScopeEventItem,
    ScopeEventOut,
    StatusBreakdown,
    TaskCreate,
    TaskDetail,
    TaskList,
    TaskOrder,
    TaskOut,
    TaskPatch,
    UncommittedScope,
)

router = APIRouter(prefix="/api/v1/platform/projects", tags=["Delivery"], route_class=BoundedIdRoute)

read_user = require_area("projects")
write_user = require_area("projects", write=True)

#: `PATCH` may only drive the two parked/working edges; `in_review` and `accepted`
#: are reachable only through submit/accept/reopen, which record who did it.
_PATCH_EDGES = {("todo", "in_progress"), ("in_progress", "todo")}


def _task_out(task: DeliveryTask) -> TaskOut:
    return TaskOut.model_validate(task)


def _project_out(project: DeliveryProject) -> ProjectOut:
    return ProjectOut.model_validate(project)


def _event_out(event: DeliveryScopeEvent) -> ScopeEventOut:
    return ScopeEventOut.model_validate(event)


def _event_items(db: Session, events: list[DeliveryScopeEvent]) -> list[ScopeEventItem]:
    """One page of scope events with `actor` named, from one batched `users` lookup."""
    actors = user_refs(db, [event.actor_user_id for event in events])
    return [
        ScopeEventItem(
            **_event_out(event).model_dump(), actor=actors.get(event.actor_user_id)
        )
        for event in events
    ]


def _order_by(order: str) -> list:
    """The sort keys for one `order` value (plan §3.5). Every variant ends in `id`, so a
    page boundary can never duplicate or drop a row on an unchanged dataset.

    `NULLS LAST` is written as an explicit leading `CASE` key: PostgreSQL and SQLite
    disagree on default null ordering, and the board must not depend on the engine.
    """
    if order == "board":
        return [
            case((DeliveryMilestone.sort_order.is_(None), 1), else_=0),
            DeliveryMilestone.sort_order.asc(),
            DeliveryTask.milestone_id.asc(),
            DeliveryTask.status.asc(),
            DeliveryTask.id.asc(),
        ]
    if order == "review_age":
        return [
            case((DeliveryTask.submitted_at.is_(None), 1), else_=0),
            DeliveryTask.submitted_at.asc(),
            DeliveryTask.id.asc(),
        ]
    return [DeliveryTask.id.asc()]



def _iso_week_start(moment) -> date:
    """The Monday of `moment`'s ISO week, **in UTC**.

    An aware value is converted first, and that conversion is the whole point: PostgreSQL
    returns `timestamptz` in the *server's* timezone, so for the hours of every day when
    the local date and the UTC date disagree, `accepted_at.date()` is a different day from
    `utc_now().date()` — and a task accepted "today" local would be bucketed into a week
    the series does not publish, dropping it from every point. Naive values are already
    UTC here (SQLite stores no offset, `db.utc_now` is UTC), so they are taken as they are.
    """
    if isinstance(moment, datetime):
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone.utc)
        day = moment.date()
    else:
        day = moment
    return day - timedelta(days=day.weekday())


#: The trend never looks back further than this many ISO weeks, inclusive of the
#: current one.
ACCEPTED_TREND_WEEKS = 12


def _accepted_trend(rows, project_created_at, now) -> list[AcceptedTrendPoint]:
    """Weekly **cumulative** committed weight of tasks *currently* accepted.

    Buckets are ISO weeks (Monday, UTC) keyed on `accepted_at`, and the window is the
    last `ACCEPTED_TREND_WEEKS` weeks ending with the current week, never starting before
    the week the project was created in. Because the series is cumulative, work accepted
    *before* the first published week is still counted in every point, so the last point
    equals `ratio.numerator` by construction.

    **A reopen removes that task from the whole series.** `reopen` clears `accepted_at`
    and moves the task out of `accepted`, so it has no bucket at all and every cumulative
    point drops by its weight. The series answers "what is accepted now, and when was it
    accepted" — never "what was accepted as of that week".
    """
    current_week = _iso_week_start(now)
    first_week = max(
        _iso_week_start(project_created_at),
        current_week - timedelta(weeks=ACCEPTED_TREND_WEEKS - 1),
    )
    if first_week > current_week:  # pragma: no cover - a project created in the future
        first_week = current_week
    weeks: list[date] = []
    cursor = first_week
    while cursor <= current_week:
        weeks.append(cursor)
        cursor += timedelta(weeks=1)

    per_week: dict[date, int] = {}
    for committed, status, _, weight, accepted_at in rows:
        if not committed or status != "accepted" or accepted_at is None:
            continue
        bucket = _iso_week_start(accepted_at)
        per_week[bucket] = per_week.get(bucket, 0) + weight

    points: list[AcceptedTrendPoint] = []
    running = 0
    # Anything accepted before the window still belongs in the first cumulative point.
    for bucket, weight in per_week.items():
        if bucket < first_week:
            running += weight
    for week in weeks:
        running += per_week.get(week, 0)
        points.append(AcceptedTrendPoint(week_start=week, accepted_weight=running))
    return points


def _by_status(rows) -> list[StatusBreakdown]:
    """One entry per `DELIVERY_TASK_STATUSES` value, **in that order, always all four**,
    from the same single scan. A status with no tasks reports zeros rather than being
    omitted, so a screen never has to decide what an absent status means."""
    buckets = {
        status: {"task_count": 0, "weight": 0, "committed_weight": 0}
        for status in DELIVERY_TASK_STATUSES
    }
    for committed, status, _, weight, _ in rows:
        bucket = buckets.get(status)
        if bucket is None:  # pragma: no cover - CHECK constraint forbids it
            continue
        bucket["task_count"] += 1
        bucket["weight"] += weight
        if committed:
            bucket["committed_weight"] += weight
    return [
        StatusBreakdown(
            status=status,
            task_count=buckets[status]["task_count"],
            weight=buckets[status]["weight"],
            committed_weight=buckets[status]["committed_weight"],
        )
        for status in DELIVERY_TASK_STATUSES
    ]


def _committed_aggregate(db: Session, project_id: int) -> tuple[int, int, list[int], dict[int, int]]:
    """`(weight, count, task_ids, per-task weights)` over the committed set.

    The first element is the live denominator; the last is what makes "the same tasks
    at different weights" visible to the baseline comparison.
    """
    rows = db.execute(
        select(DeliveryTask.id, DeliveryTask.weight).where(
            DeliveryTask.project_id == project_id, DeliveryTask.committed.is_(True)
        )
    ).all()
    weights = {task_id: weight for task_id, weight in rows}
    return sum(weights.values()), len(weights), sorted(weights), weights


def _weights_at_latest_baseline(
    db: Session, project_id: int, current_weights: dict[int, int]
) -> dict[int, int]:
    """Each committed task's weight **as of the latest baseline**, from history alone.

    The baseline row records only a *total* `committed_weight`, and its `task_ids_json`
    is a documented array of ids whose shape is not ours to change — so offsetting
    re-weights (2, 8) -> (3, 7) looked identical to it. The per-task weights are
    recoverable without a schema change, because every weight change already writes a
    `weight_changed` scope event carrying `from_weight`:

    - the project's latest `baseline_set` event is the marker (events are ordered by
      `id`, which is also the order they were appended in);
    - for each committed task, the **earliest** `weight_changed` event after that marker
      records, in `from_weight`, the weight the task was carrying when the marker was
      written — later events describe later states and must not override it;
    - a task with no such event has not been re-weighted since, so its current weight
      *is* its baseline weight.

    With no `baseline_set` event at all (a baseline row predating the history) there is
    nothing to recover and the current weights are returned unchanged, which leaves the
    cheaper total-weight comparison as the only guard for that case.
    """
    if not current_weights:
        return {}
    marker = db.scalar(
        select(func.max(DeliveryScopeEvent.id)).where(
            DeliveryScopeEvent.project_id == project_id,
            DeliveryScopeEvent.kind == "baseline_set",
        )
    )
    at_baseline = dict(current_weights)
    if marker is None:
        return at_baseline
    rows = db.execute(
        select(DeliveryScopeEvent.task_id, DeliveryScopeEvent.from_weight)
        .where(
            DeliveryScopeEvent.project_id == project_id,
            DeliveryScopeEvent.kind == "weight_changed",
            DeliveryScopeEvent.id > marker,
            DeliveryScopeEvent.task_id.in_(current_weights),
        )
        .order_by(DeliveryScopeEvent.id)
    ).all()
    recovered: set[int] = set()
    for task_id, from_weight in rows:
        if task_id in recovered or from_weight is None:
            continue
        recovered.add(task_id)
        at_baseline[task_id] = from_weight
    return at_baseline


def _committed_weight(db: Session, project_id: int) -> int:
    return _committed_aggregate(db, project_id)[0]


def _require_task(ctx: WriteContext, task_id: int) -> DeliveryTask:
    """A task of *this* project, re-read under the lock. Foreign ids are a 404."""
    assert ctx.project is not None
    task = ctx.db.get(DeliveryTask, task_id, populate_existing=True)
    if task is None or task.project_id != ctx.project.id:
        raise not_found()
    return task


def authorize_task_patch(ctx: WriteContext, task_id: int, payload: TaskPatch) -> DeliveryTask:
    """`PATCH task` authorization, in one place (finding r2-1).

    The route gates on the area's *read* authority, so everything that decides whether
    this actor may make *this* edit lives here: the task must belong to the project,
    a member-authority actor must be its assignee, and a member-authority actor must
    not be reaching for a manager-only field. `run_write` calls this before returning
    any stored receipt and the handler calls it again under the locks, so a replay can
    never be more permissive than the request it receipts.

    Authorization only: no version check, no status check. A replay legitimately holds
    a stale version, and the state it describes has already been committed.
    """
    task = _require_task(ctx, task_id)
    if ctx.authority in ("admin", "manager"):
        return task
    if task.assignee_user_id != ctx.actor.id:
        # Non-assignment is an existence-style refusal: it discloses nothing about the
        # task's state.
        raise not_found()
    offending = [name for name in MANAGER_ONLY_TASK_FIELDS if name in payload.model_fields_set]
    if offending:
        # Named, never silently dropped — and only on a task the actor can already
        # read, so the 422 discloses nothing.
        raise DeliveryError(
            422,
            "FIELD_NOT_PERMITTED",
            "Those fields are manager-only on this project.",
            {"fields": offending},
        )
    return task


def authorize_task_submit(ctx: WriteContext, task_id: int) -> DeliveryTask:
    """`POST task/submit` authorization: admin, PM, or the assignee — nothing else."""
    task = _require_task(ctx, task_id)
    if ctx.authority not in ("admin", "manager") and task.assignee_user_id != ctx.actor.id:
        raise not_found()
    return task


def _scope_event(
    ctx: WriteContext,
    task: DeliveryTask | None,
    kind: str,
    *,
    committed_weight_after: int,
    reason: str = "",
    from_weight: int | None = None,
    to_weight: int | None = None,
    from_status: str | None = None,
    to_status: str | None = None,
) -> None:
    """Append-only history, in the effect's own transaction.

    `committed_weight_after` is the running denominator, so the activity feed and
    §6's counters read without replaying anything.
    """
    assert ctx.project is not None
    ctx.db.add(
        DeliveryScopeEvent(
            project_id=ctx.project.id,
            task_id=None if task is None else task.id,
            task_title=None if task is None else task.title,
            kind=kind,
            actor_user_id=ctx.actor.id,
            from_weight=from_weight,
            to_weight=to_weight,
            from_status=from_status,
            to_status=to_status,
            committed_weight_after=committed_weight_after,
            reason=reason,
            created_at=ctx.now,
        )
    )


def _check_weight(weight: int) -> int:
    if weight <= 0 or weight > MAX_TASK_WEIGHT:
        raise DeliveryError(
            422,
            "WEIGHT_INVALID",
            f"Task weight must be an integer between 1 and {MAX_TASK_WEIGHT}.",
            {"weight": weight, "max_weight": MAX_TASK_WEIGHT},
        )
    return weight


def _check_milestone(ctx: WriteContext, milestone_id: int | None) -> None:
    """Containment, checked in code because SQLite enforces no FK (§3.5)."""
    assert ctx.project is not None
    if milestone_id is None:
        return
    found = ctx.db.scalar(
        select(DeliveryMilestone.id).where(
            DeliveryMilestone.id == milestone_id, DeliveryMilestone.project_id == ctx.project.id
        )
    )
    if found is None:
        # A foreign milestone id must not confirm that it exists.
        raise not_found()


def _check_assignee(ctx: WriteContext, assignee_user_id: int | None) -> None:
    assert ctx.project is not None
    if assignee_user_id is None:
        return
    target = ctx.db.get(User, assignee_user_id, populate_existing=True)
    if target is None or not target.active:
        raise not_found()
    member = ctx.db.scalar(
        select(DeliveryProjectMember.id).where(
            DeliveryProjectMember.project_id == ctx.project.id,
            DeliveryProjectMember.user_id == assignee_user_id,
        )
    )
    if member is None:
        raise DeliveryError(
            409,
            "ASSIGNEE_NOT_MEMBER",
            "Add this user to the project before assigning work to them.",
            {"user_id": assignee_user_id},
        )


# --------------------------------------------------------------------------- #
# Task reads (§5.2)
# --------------------------------------------------------------------------- #


@router.get("/{project_id}/tasks", response_model=Envelope[TaskList], summary="List project tasks")
def list_tasks(
    project_id: int,
    # Bounded exactly like `GET /platform/reviews` bounds its own filters: a 32-bit
    # column cannot hold a larger id, and handed to the driver it is a cast failure
    # (`NumericValueOutOfRange` -> `DataError` -> 500), not a lookup miss. A *query*
    # filter is not a path id, so the answer is 422 and not the generic 404: the route
    # and the project are already readable, so nothing is disclosed by saying the filter
    # is malformed, and a silent empty page would hide the client's bug.
    milestone_id: int | None = Query(default=None, ge=MIN_PLATFORM_ID, le=MAX_PLATFORM_ID),
    status: str | None = Query(default=None, pattern="^(todo|in_progress|in_review|accepted)$"),
    assignee_user_id: int | None = Query(default=None, ge=MIN_PLATFORM_ID, le=MAX_PLATFORM_ID),
    committed: bool | None = Query(default=None),
    order: TaskOrder = Query(default="id"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    project, authority = require_readable_project(db, user, project_id)
    conditions = [DeliveryTask.project_id == project.id]
    if milestone_id is not None:
        conditions.append(DeliveryTask.milestone_id == milestone_id)
    if status is not None:
        conditions.append(DeliveryTask.status == status)
    if assignee_user_id is not None:
        conditions.append(DeliveryTask.assignee_user_id == assignee_user_id)
    if committed is not None:
        conditions.append(DeliveryTask.committed.is_(committed))
    total = db.scalar(select(func.count()).select_from(DeliveryTask).where(*conditions)) or 0
    statement = select(DeliveryTask).where(*conditions)
    if order == "board":
        statement = statement.outerjoin(
            DeliveryMilestone, DeliveryMilestone.id == DeliveryTask.milestone_id
        )
    rows = db.scalars(
        statement.order_by(*_order_by(order)).limit(limit).offset(offset)
    ).all()
    return ok(
        TaskList(
            items=task_refs(
                db,
                list(rows),
                project_id=project.id,
                actor=authz.actor_of(user),
                authority=authority,
            ),
            total=total,
        )
    )


@router.get("/{project_id}/tasks/{task_id}", response_model=Envelope[TaskDetail], summary="Read one task")
def read_task(
    project_id: int,
    task_id: int,
    response: Response,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """`limit`/`offset` page `history` — the task's own scope and reopen events.

    `ETag` stays the task's `version`. The added fields (names, `history`) are **not**
    part of the concurrency token: they can change without the row's version changing,
    which is correct, because `If-Match` guards the row the write targets, not the
    caller's view of other people's names.
    """
    project, authority = require_readable_project(db, user, project_id)
    task = db.get(DeliveryTask, task_id)
    if task is None or task.project_id != project.id:
        raise not_found()
    hydrated = task_refs(
        db, [task], project_id=project.id, actor=authz.actor_of(user), authority=authority
    )[0]
    history_total = (
        db.scalar(
            select(func.count())
            .select_from(DeliveryScopeEvent)
            .where(DeliveryScopeEvent.task_id == task.id)
        )
        or 0
    )
    events = db.scalars(
        select(DeliveryScopeEvent)
        .where(DeliveryScopeEvent.task_id == task.id)
        .order_by(DeliveryScopeEvent.created_at.desc(), DeliveryScopeEvent.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    response.headers[ETAG_HEADER] = etag(task.version)
    return ok(
        TaskDetail(
            **hydrated.model_dump(),
            history=_event_items(db, list(events)),
            history_total=history_total,
        )
    )


@router.get("/{project_id}/activity", response_model=Envelope[ActivityList], summary="Scope and reopen history")
def read_activity(
    project_id: int,
    kind: str | None = Query(
        default=None,
        pattern="^(baseline_set|task_committed|task_uncommitted|weight_changed|task_removed|reopened)$",
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """Newest first, and never truncated by a baseline — unlike §6's counters."""
    project, _ = require_readable_project(db, user, project_id)
    conditions = [DeliveryScopeEvent.project_id == project.id]
    if kind is not None:
        conditions.append(DeliveryScopeEvent.kind == kind)
    total = db.scalar(select(func.count()).select_from(DeliveryScopeEvent).where(*conditions)) or 0
    rows = db.scalars(
        select(DeliveryScopeEvent)
        .where(*conditions)
        .order_by(DeliveryScopeEvent.created_at.desc(), DeliveryScopeEvent.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return ok(ActivityList(items=_event_items(db, list(rows)), total=total))


# --------------------------------------------------------------------------- #
# Progress (§6) — derived at read time, nothing stored, nothing settable
# --------------------------------------------------------------------------- #


@router.get("/{project_id}/progress", response_model=Envelope[ProgressOut], summary="Derived delivery progress")
def read_progress(
    project_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    project, _ = require_readable_project(db, user, project_id)
    rows = db.execute(
        select(
            DeliveryTask.committed,
            DeliveryTask.status,
            DeliveryTask.milestone_id,
            DeliveryTask.weight,
            # Appended last so every positional index below is unchanged. This one extra
            # column is the whole cost of `accepted_trend`: no extra query.
            DeliveryTask.accepted_at,
        ).where(DeliveryTask.project_id == project.id)
    ).all()

    committed_weight = sum(weight for committed, _, _, weight, _ in rows if committed)
    committed_count = sum(1 for committed, _, _, _, _ in rows if committed)
    accepted_weight = sum(
        weight for committed, status, _, weight, _ in rows if committed and status == "accepted"
    )
    accepted_count = sum(1 for committed, status, _, _, _ in rows if committed and status == "accepted")
    uncommitted_weight = sum(weight for committed, _, _, weight, _ in rows if not committed)
    uncommitted_count = sum(1 for committed, _, _, _, _ in rows if not committed)

    # Empty scope is not complete: zero committed units is "nothing committed", not
    # "everything accepted", and 0/0 is reported as-is and never divided.
    complete = (
        committed_count > 0 and accepted_count == committed_count and accepted_weight == committed_weight
    )

    per_milestone: dict[int, dict[str, int]] = {}
    for committed, status, milestone_id, weight, _ in rows:
        if milestone_id is None or not committed:
            continue
        bucket = per_milestone.setdefault(
            milestone_id, {"committed_weight": 0, "accepted_weight": 0, "committed": 0, "accepted": 0}
        )
        bucket["committed_weight"] += weight
        bucket["committed"] += 1
        if status == "accepted":
            bucket["accepted_weight"] += weight
            bucket["accepted"] += 1

    current = db.scalar(
        select(DeliveryScopeBaseline)
        .where(DeliveryScopeBaseline.project_id == project.id)
        .order_by(DeliveryScopeBaseline.sequence.desc())
        .limit(1)
    )
    original = db.scalar(
        select(DeliveryScopeBaseline).where(
            DeliveryScopeBaseline.project_id == project.id, DeliveryScopeBaseline.sequence == 1
        )
    )

    # One batched lookup for at most two user ids: the current and the original
    # baseline's author.
    baseline_authors = user_refs(
        db,
        [row.created_by_user_id for row in (current, original) if row is not None],
    )

    def _baseline_out(row: DeliveryScopeBaseline | None) -> ProgressBaseline | None:
        if row is None:
            return None
        return ProgressBaseline(
            sequence=row.sequence,
            committed_weight=row.committed_weight,
            committed_task_count=row.committed_task_count,
            created_at=row.created_at,
            created_by=baseline_authors.get(row.created_by_user_id),
        )

    # Counters are *since the current baseline*: they answer "how far has scope moved
    # since we last agreed it", not "ever". The activity feed keeps the full history.
    event_conditions = [DeliveryScopeEvent.project_id == project.id]
    if current is not None:
        event_conditions.append(DeliveryScopeEvent.created_at >= current.created_at)
    events = db.execute(
        select(
            DeliveryScopeEvent.kind,
            DeliveryScopeEvent.task_id,
            DeliveryScopeEvent.from_weight,
            DeliveryScopeEvent.to_weight,
            DeliveryScopeEvent.created_at,
            # Appended last so every positional index above is unchanged.
            DeliveryScopeEvent.task_title,
        ).where(*event_conditions)
    ).all()
    scope_kinds = ("task_committed", "task_uncommitted", "weight_changed", "task_removed")
    scope_events = [event for event in events if event[0] in scope_kinds]
    added = sum(event[3] or 0 for event in scope_events if event[0] == "task_committed")
    removed = sum(event[2] or 0 for event in scope_events if event[0] in ("task_uncommitted", "task_removed"))
    weight_changed = sum(1 for event in scope_events if event[0] == "weight_changed")
    last_at = max((event[4] for event in scope_events), default=None)

    reopen_events = [event for event in events if event[0] == "reopened"]
    reopen_by_task: dict[int, ReopenedTask] = {}
    for _, task_id, _, _, created_at, task_title in reopen_events:
        if task_id is None:
            continue
        held = reopen_by_task.get(task_id)
        if held is None:
            reopen_by_task[task_id] = ReopenedTask(
                task_id=task_id, count=1, last_at=created_at, task_title=task_title
            )
        else:
            # The most recent event's snapshot wins: a renamed task should read as its
            # latest recorded title, and an older row's title is still a fallback.
            latest = created_at >= held.last_at
            reopen_by_task[task_id] = ReopenedTask(
                task_id=task_id,
                count=held.count + 1,
                last_at=max(held.last_at, created_at),
                task_title=(task_title if latest else held.task_title) or held.task_title,
            )

    payload = ProgressOut(
        project_id=project.id,
        committed_weight=committed_weight,
        accepted_weight=accepted_weight,
        committed_task_count=committed_count,
        accepted_task_count=accepted_count,
        ratio=Ratio(numerator=accepted_weight, denominator=committed_weight),
        complete=complete,
        baseline=_baseline_out(current),
        original_baseline=_baseline_out(original),
        scope_delta=None
        if current is None
        else ScopeDelta(
            weight=committed_weight - current.committed_weight,
            task_count=committed_count - current.committed_task_count,
        ),
        scope_changes=ScopeChanges(
            total=len(scope_events),
            committed_weight_added=added,
            committed_weight_removed=removed,
            weight_changed_count=weight_changed,
            last_at=last_at,
        ),
        reopens=Reopens(
            total=len(reopen_events),
            tasks=sorted(reopen_by_task.values(), key=lambda item: item.task_id),
        ),
        uncommitted=UncommittedScope(task_count=uncommitted_count, weight=uncommitted_weight),
        by_status=_by_status(rows),
        accepted_trend=_accepted_trend(rows, project.created_at, utc_now()),
        milestones=[
            MilestoneProgress(
                milestone_id=milestone_id,
                committed_weight=bucket["committed_weight"],
                accepted_weight=bucket["accepted_weight"],
                committed_task_count=bucket["committed"],
                accepted_task_count=bucket["accepted"],
                complete=bucket["committed"] > 0
                and bucket["accepted"] == bucket["committed"]
                and bucket["accepted_weight"] == bucket["committed_weight"],
            )
            for milestone_id, bucket in sorted(per_milestone.items())
        ],
    )
    return ok(payload)


# --------------------------------------------------------------------------- #
# Task writes (§5.3)
# --------------------------------------------------------------------------- #


@router.post(
    "/{project_id}/tasks",
    status_code=201,
    summary="Create a task",
    responses=write_envelope(TaskOut, 201),
)
def create_task(
    request: Request,
    project_id: int,
    payload: TaskCreate,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, TaskOut]:
        assert ctx.project is not None
        _check_weight(payload.weight)
        _check_milestone(ctx, payload.milestone_id)
        _check_assignee(ctx, payload.assignee_user_id)
        task = DeliveryTask(
            project_id=ctx.project.id,
            milestone_id=payload.milestone_id,
            title=payload.title,
            description=payload.description,
            weight=payload.weight,
            committed=False,
            assignee_user_id=payload.assignee_user_id,
            status="todo",
            reopen_count=0,
            version=1,
        )
        ctx.db.add(task)
        ctx.db.flush()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.task.created",
            f"delivery_task:{task.id}",
            {"title": task.title, "weight": task.weight, "version_after": task.version},
            project_id=ctx.project.id,
        )
        return 201, _task_out(task)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        user_ids=[payload.assignee_user_id] if payload.assignee_user_id else [],
        idempotency="required",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.patch(
    "/{project_id}/tasks/{task_id}",
    summary="Update a task",
    responses=write_envelope(TaskOut),
)
def patch_task(
    request: Request,
    project_id: int,
    task_id: int,
    payload: TaskPatch,
    # Gates on `projects` **read** (§4.1's one deliberate asymmetry): an assignee with
    # no area write must still update and park their own work. The field set is then
    # decided by object authority, below.
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
):
    def authorize(ctx: WriteContext) -> DeliveryTask:
        return authorize_task_patch(ctx, task_id, payload)

    def perform(ctx: WriteContext) -> tuple[int, TaskOut]:
        assert ctx.project is not None
        # The same authorization the replay gate applied, re-run under the locks.
        task = authorize(ctx)
        expected = parse_if_match(request)
        require_current_version(task, expected)
        fields = payload.model_dump(exclude_unset=True)
        manager_authority = ctx.authority in ("admin", "manager")

        values: dict = {}
        if "description" in fields:
            values["description"] = fields["description"]
        if manager_authority:
            if "title" in fields and fields["title"] is not None:
                values["title"] = fields["title"]
            if "weight" in fields and fields["weight"] is not None:
                if task.committed:
                    # A committed task's weight is fixed: the denominator must not move
                    # without a scope event.
                    raise DeliveryError(
                        409, "WEIGHT_IMMUTABLE", "Uncommit this task before changing its weight."
                    )
                values["weight"] = _check_weight(fields["weight"])
            if "milestone_id" in fields:
                _check_milestone(ctx, fields["milestone_id"])
                values["milestone_id"] = fields["milestone_id"]
            if "assignee_user_id" in fields:
                _check_assignee(ctx, fields["assignee_user_id"])
                values["assignee_user_id"] = fields["assignee_user_id"]
        if "status" in fields and fields["status"] is not None:
            if (task.status, fields["status"]) not in _PATCH_EDGES:
                raise DeliveryError(
                    409,
                    "INVALID_TRANSITION",
                    "Use submit, accept or reopen for that transition.",
                    {"from_status": task.status, "to_status": fields["status"]},
                )
            values["status"] = fields["status"]

        before_weight, before_status = task.weight, task.status
        updated = versioned_update(
            ctx.db,
            DeliveryTask,
            task.id,
            expected,
            values,
            extra_where=(DeliveryTask.project_id == ctx.project.id,),
            now=ctx.now,
        )
        if updated is None:  # pragma: no cover - containment already 404s above
            raise not_found()
        if "weight" in values:
            _scope_event(
                ctx,
                updated,
                "weight_changed",
                committed_weight_after=_committed_weight(ctx.db, ctx.project.id),
                from_weight=before_weight,
                to_weight=updated.weight,
            )
            audit(
                ctx.db,
                ctx.actor,
                "delivery.scope.weight_changed",
                f"delivery_task:{updated.id}",
                {
                    "from_weight": before_weight,
                    "to_weight": updated.weight,
                    "version_before": expected,
                    "version_after": updated.version,
                },
                project_id=ctx.project.id,
            )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.task.updated",
            f"delivery_task:{updated.id}",
            {
                "fields": sorted(values),
                "from_status": before_status,
                "to_status": updated.status,
                "version_before": expected,
                "version_after": updated.version,
            },
            project_id=ctx.project.id,
        )
        return 200, _task_out(updated)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        # Authority is decided inside `perform`, by field: this is the one route where
        # member authority is a legitimate writer. `run_write` still refuses authority
        # `none`, and the area is re-checked for *read* — an assignee has no write.
        require_authority=(),
        area_write=False,
        route_authorize=authorize,
        user_ids=[payload.assignee_user_id] if payload.assignee_user_id else [],
        idempotency="optional",
        body=payload,
    )


@router.post(
    "/{project_id}/tasks/{task_id}/submit",
    summary="Submit a task for review",
    responses=write_envelope(TaskOut),
)
def submit_task(
    request: Request,
    project_id: int,
    task_id: int,
    payload: NoteBody,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
):
    """Admin, PM, or any member-authority actor the task is assigned to."""

    def authorize(ctx: WriteContext) -> DeliveryTask:
        return authorize_task_submit(ctx, task_id)

    def perform(ctx: WriteContext) -> tuple[int, TaskOut]:
        assert ctx.project is not None
        task = authorize(ctx)
        expected = parse_if_match(request)
        require_current_version(task, expected)
        updated = versioned_update(
            ctx.db,
            DeliveryTask,
            task.id,
            expected,
            {
                "status": "in_review",
                "submitted_by_user_id": ctx.actor.id,
                "submitted_at": ctx.now,
            },
            # Submission is allowed from `in_progress` only: there is no
            # `todo → in_review` edge, so the assignee moves it along first.
            extra_where=(
                DeliveryTask.project_id == ctx.project.id,
                DeliveryTask.status == "in_progress",
            ),
            now=ctx.now,
        )
        if updated is None:
            raise DeliveryError(
                409,
                "INVALID_TRANSITION",
                "Only an in-progress task can be submitted for review.",
                {"from_status": task.status},
            )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.task.submitted",
            f"delivery_task:{updated.id}",
            {
                "from_status": "in_progress",
                "to_status": updated.status,
                "submitted_by_user_id": ctx.actor.id,
                "note": payload.note,
                "version_before": expected,
                "version_after": updated.version,
            },
            project_id=ctx.project.id,
        )
        return 200, _task_out(updated)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        require_authority=(),
        # Gates on the area's *read* authority: a `viewer` assignee must be able to
        # submit their own work (§4.1's one deliberate asymmetry).
        area_write=False,
        route_authorize=authorize,
        idempotency="optional",
        body=payload,
    )


@router.post(
    "/{project_id}/tasks/{task_id}/accept",
    summary="Accept a submitted task",
    responses=write_envelope(TaskOut),
)
def accept_task(
    request: Request,
    project_id: int,
    task_id: int,
    payload: NoteBody,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """Acceptance is human and never self (§3.3).

    The refusal lives **inside** the UPDATE predicate, so no interleaving can produce
    a self-accepted row; `ck_delivery_task_no_self_accept` is the second line of
    defence for any future code path that forgets it.
    """

    def perform(ctx: WriteContext) -> tuple[int, TaskOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        task = _require_task(ctx, task_id)
        require_current_version(task, expected)
        updated = versioned_update(
            ctx.db,
            DeliveryTask,
            task.id,
            expected,
            {
                "status": "accepted",
                "accepted_by_user_id": ctx.actor.id,
                "accepted_at": ctx.now,
            },
            extra_where=(
                DeliveryTask.project_id == ctx.project.id,
                DeliveryTask.status == "in_review",
                DeliveryTask.submitted_by_user_id.is_not(None),
                DeliveryTask.submitted_by_user_id != ctx.actor.id,
            ),
            now=ctx.now,
        )
        if updated is None:
            # Classified in this order, against the row as it actually is.
            if task.submitted_by_user_id == ctx.actor.id:
                raise DeliveryError(
                    409,
                    "SELF_ACCEPTANCE_FORBIDDEN",
                    "You submitted this task, so you cannot accept it. It needs a different reviewer.",
                    {"submitted_by_user_id": task.submitted_by_user_id},
                )
            raise DeliveryError(
                409,
                "TASK_NOT_IN_REVIEW",
                "Only a task awaiting review can be accepted.",
                {"status": task.status},
            )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.task.accepted",
            f"delivery_task:{updated.id}",
            {
                "from_status": "in_review",
                "to_status": updated.status,
                "submitted_by_user_id": updated.submitted_by_user_id,
                "accepted_by_user_id": ctx.actor.id,
                "note": payload.note,
                "version_before": expected,
                "version_after": updated.version,
            },
            project_id=ctx.project.id,
        )
        return 200, _task_out(updated)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="optional",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.post(
    "/{project_id}/tasks/{task_id}/reopen",
    summary="Reopen a submitted or accepted task",
    responses=write_envelope(TaskOut),
)
def reopen_task(
    request: Request,
    project_id: int,
    task_id: int,
    payload: ReasonBody,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, TaskOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        task = _require_task(ctx, task_id)
        require_current_version(task, expected)
        before_status = task.status
        updated = versioned_update(
            ctx.db,
            DeliveryTask,
            task.id,
            expected,
            {
                "status": "in_progress",
                "accepted_by_user_id": None,
                "accepted_at": None,
                # Clearing the submitter is intentional: after a reopen the *next*
                # submitter is recorded, so the previous one is no longer barred from
                # accepting somebody else's resubmission.
                "submitted_by_user_id": None,
                "submitted_at": None,
                "reopen_count": DeliveryTask.__table__.c.reopen_count + 1,
            },
            extra_where=(
                DeliveryTask.project_id == ctx.project.id,
                DeliveryTask.status.in_(("in_review", "accepted")),
            ),
            now=ctx.now,
        )
        if updated is None:
            raise DeliveryError(
                409,
                "INVALID_TRANSITION",
                "Only a submitted or accepted task can be reopened.",
                {"from_status": task.status},
            )
        _scope_event(
            ctx,
            updated,
            "reopened",
            committed_weight_after=_committed_weight(ctx.db, ctx.project.id),
            reason=payload.reason,
            from_status=before_status,
            to_status=updated.status,
        )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.task.reopened",
            f"delivery_task:{updated.id}",
            {
                "from_status": before_status,
                "to_status": updated.status,
                "reason": payload.reason,
                "reopen_count": updated.reopen_count,
                "version_before": expected,
                "version_after": updated.version,
            },
            project_id=ctx.project.id,
        )
        return 200, _task_out(updated)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="optional",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


def _commit_toggle(
    request: Request,
    db: Session,
    user: User,
    project_id: int,
    task_id: int,
    payload,
    *,
    committed: bool,
):
    """`commit` and `uncommit` share one shape: a predicate on the current flag."""

    def perform(ctx: WriteContext) -> tuple[int, TaskOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        task = _require_task(ctx, task_id)
        require_current_version(task, expected)
        if not committed and task.committed and task.status == "accepted":
            raise DeliveryError(
                409,
                "CANNOT_UNCOMMIT_ACCEPTED",
                "Reopen this task before taking it out of committed scope.",
                {"status": task.status},
            )
        updated = versioned_update(
            ctx.db,
            DeliveryTask,
            task.id,
            expected,
            {"committed": committed},
            extra_where=(
                DeliveryTask.project_id == ctx.project.id,
                DeliveryTask.committed.is_(not committed),
            ),
            now=ctx.now,
        )
        if updated is None:
            # A no-op repeat is a conflict, not a silent success: scope history has
            # to stay honest about what actually moved.
            raise DeliveryError(
                409,
                "SCOPE_UNCHANGED",
                "That task is already in the state you asked for.",
                {"committed": task.committed},
            )
        after = _committed_weight(ctx.db, ctx.project.id)
        _scope_event(
            ctx,
            updated,
            "task_committed" if committed else "task_uncommitted",
            committed_weight_after=after,
            reason=payload.reason,
            from_weight=None if committed else updated.weight,
            to_weight=updated.weight if committed else None,
        )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.scope.committed" if committed else "delivery.scope.uncommitted",
            f"delivery_task:{updated.id}",
            {
                "weight": updated.weight,
                "committed_weight_after": after,
                "reason": payload.reason,
                "version_before": expected,
                "version_after": updated.version,
            },
            project_id=ctx.project.id,
        )
        return 200, _task_out(updated)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="optional",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.post(
    "/{project_id}/tasks/{task_id}/commit",
    summary="Put a task into committed scope",
    responses=write_envelope(TaskOut),
)
def commit_task(
    request: Request,
    project_id: int,
    task_id: int,
    payload: OptionalReasonBody,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    return _commit_toggle(request, db, user, project_id, task_id, payload, committed=True)


@router.post(
    "/{project_id}/tasks/{task_id}/uncommit",
    summary="Take a task out of committed scope",
    responses=write_envelope(TaskOut),
)
def uncommit_task(
    request: Request,
    project_id: int,
    task_id: int,
    payload: ReasonBody,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    return _commit_toggle(request, db, user, project_id, task_id, payload, committed=False)


# --------------------------------------------------------------------------- #
# Scope baseline (§3.4, §5.3)
# --------------------------------------------------------------------------- #


@router.post(
    "/{project_id}/scope/baseline",
    status_code=201,
    summary="Snapshot the committed scope",
    responses=write_envelope(BaselineCreated, 201),
)
def set_baseline(
    request: Request,
    project_id: int,
    payload: OptionalReasonBody,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """The one create that carries both `Idempotency-Key` and `If-Match`, because it
    also bumps the project row. `uq_delivery_baseline_project_sequence` is the guard:
    two concurrent baselines collide there, not in a lock."""

    def perform(ctx: WriteContext) -> tuple[int, BaselineCreated]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        # The baseline's `If-Match` is on the *project* row, which this call bumps.
        require_current_version(ctx.project, expected)
        weight, count, task_ids, weights = _committed_aggregate(ctx.db, ctx.project.id)
        current = ctx.db.scalar(
            select(DeliveryScopeBaseline)
            .where(DeliveryScopeBaseline.project_id == ctx.project.id)
            .order_by(DeliveryScopeBaseline.sequence.desc())
            .limit(1)
        )
        # "Unchanged" means the committed *scope*, not just its membership: a
        # re-weighted commitment is a scope change even when the same task ids carry it.
        # Three comparisons, cheapest first, and all three must agree before a caller is
        # told nothing moved: the id set, the total weight, and — because two offsetting
        # re-weights leave the total alone — each task's own weight at the baseline,
        # reconstructed from the scope history (review r1-1). No stored shape changes
        # and no contract field moves.
        if (
            current is not None
            and json.loads(current.task_ids_json) == task_ids
            and current.committed_weight == weight
            and _weights_at_latest_baseline(ctx.db, ctx.project.id, weights) == weights
        ):
            raise DeliveryError(
                409,
                "BASELINE_UNCHANGED",
                "The committed set is identical to the current baseline.",
                {"sequence": current.sequence},
            )
        baseline = DeliveryScopeBaseline(
            project_id=ctx.project.id,
            sequence=1 if current is None else current.sequence + 1,
            committed_weight=weight,
            committed_task_count=count,
            task_ids_json=json.dumps(task_ids),
            reason=payload.reason,
            created_by_user_id=ctx.actor.id,
            created_at=ctx.now,
        )
        ctx.db.add(baseline)
        ctx.db.flush()
        # The project's own `version` is bumped by the same conditional update, so the
        # client's `If-Match` genuinely applies to this write.
        project = versioned_update(ctx.db, DeliveryProject, ctx.project.id, expected, {}, now=ctx.now)
        if project is None:  # pragma: no cover - no guard predicate on the project row
            raise not_found()
        _scope_event(ctx, None, "baseline_set", committed_weight_after=weight, reason=payload.reason)
        audit(
            ctx.db,
            ctx.actor,
            "delivery.scope.baseline_set",
            f"delivery_scope_baseline:{baseline.id}",
            {
                "sequence": baseline.sequence,
                "committed_weight": weight,
                "committed_task_count": count,
                "version_before": expected,
                "version_after": project.version,
            },
            project_id=ctx.project.id,
        )
        return 201, BaselineCreated(
            baseline=BaselineOut(
                id=baseline.id,
                project_id=baseline.project_id,
                sequence=baseline.sequence,
                committed_weight=baseline.committed_weight,
                committed_task_count=baseline.committed_task_count,
                task_ids=task_ids,
                reason=baseline.reason,
                created_by_user_id=baseline.created_by_user_id,
                created_at=baseline.created_at,
            ),
            project=_project_out(project),
        )

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="required",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


# --------------------------------------------------------------------------- #
# Repo link (§2.7, §5.3)
# --------------------------------------------------------------------------- #


@router.post(
    "/{project_id}/repo-link",
    status_code=201,
    summary="Reserve a repository for a project",
    responses=write_envelope(RepoLinkOut, 201),
)
def create_repo_link(
    request: Request,
    project_id: int,
    payload: RepoLinkCreate,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """One repo to one project, keyed on the provider's immutable id. The two unique
    constraints are the reservation; these pre-checks only turn them into usable codes."""

    def perform(ctx: WriteContext) -> tuple[int, RepoLinkOut]:
        assert ctx.project is not None
        held = ctx.db.scalar(
            select(DeliveryRepoLink.id).where(DeliveryRepoLink.project_id == ctx.project.id)
        )
        if held is not None:
            raise DeliveryError(
                409, "PROJECT_ALREADY_LINKED", "This project already has a repository link."
            )
        reserved = ctx.db.scalar(
            select(DeliveryRepoLink.id).where(
                DeliveryRepoLink.provider == payload.provider,
                DeliveryRepoLink.provider_repo_id == payload.provider_repo_id,
            )
        )
        if reserved is not None:
            raise DeliveryError(
                409, "REPO_ALREADY_LINKED", "That repository is already reserved by another project."
            )
        link = DeliveryRepoLink(
            project_id=ctx.project.id,
            provider=payload.provider,
            provider_repo_id=payload.provider_repo_id,
            provider_repo_name=payload.provider_repo_name,
            reserved_by_user_id=ctx.actor.id,
            version=1,
        )
        ctx.db.add(link)
        ctx.db.flush()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.repo_link.created",
            f"delivery_repo_link:{link.id}",
            {
                "provider": link.provider,
                "provider_repo_id": link.provider_repo_id,
                "version_after": link.version,
            },
            project_id=ctx.project.id,
        )
        return 201, RepoLinkOut.model_validate(link)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="required",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.delete(
    "/{project_id}/repo-link/{repo_link_id}",
    summary="Release a project's repository reservation",
    responses=write_envelope(DeletedOut),
)
def delete_repo_link(
    request: Request,
    project_id: int,
    repo_link_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """The link id is part of the path on purpose.

    Resolving the link by project alone let a stale DELETE release a *replacement*
    reservation: every new link starts at `version=1`, so a client that read link A,
    lost the race to "delete A, reserve B" and retried its delete with A's version
    found B sitting at exactly that version and released it (QA W4, Important).
    Naming the link turns that retry into a lookup miss — the generic 404 — while
    `If-Match` still guards the link the caller did name.
    """

    def perform(ctx: WriteContext) -> tuple[int, DeletedOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        # Containment on *both* keys. A link id belonging to another project, or to a
        # link this project has since replaced, is indistinguishable from an id that
        # never existed. Project authorization already ran in `run_write`, so this 404
        # is only ever about existence.
        link = ctx.db.scalar(
            select(DeliveryRepoLink).where(
                DeliveryRepoLink.id == repo_link_id,
                DeliveryRepoLink.project_id == ctx.project.id,
            )
        )
        if link is None:
            raise not_found()
        require_current_version(link, expected)
        detail = {"provider": link.provider, "provider_repo_id": link.provider_repo_id}
        link_id = link.id
        removed = versioned_delete(
            ctx.db,
            DeliveryRepoLink,
            link.id,
            expected,
            extra_where=(DeliveryRepoLink.project_id == ctx.project.id,),
        )
        if not removed:  # pragma: no cover - containment already 404s above
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.repo_link.deleted",
            f"delivery_repo_link:{link_id}",
            {**detail, "version_before": expected},
            project_id=ctx.project.id,
        )
        return 200, DeletedOut(deleted=True)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        idempotency="optional",
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )

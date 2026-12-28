"""The Reviews queue (plan §4) — the one cross-project delivery read.

Every other W4/W5 delivery read is scoped under `/projects/{project_id}`; this one is
not a project-scoped resource, so it sits at the platform root with the same prefix,
tags and error responses.

Two rules shape it:

- **Only work the caller could actually accept is returned.** Acceptance needs `admin`
  or `manager` authority on the owning project, so a `viewer` — and a manager with no
  manager-kind membership — gets `{"items": [], "total": 0}`. A queue that listed items
  the caller cannot act on would be a disclosure channel.
- **Authority is resolved in SQL, not in Python.** `visible_project_ids` returns a
  Python `set` and would become an unbounded `IN` list for a manager with many
  memberships. The predicate here is the exact `project_authority` rule
  (`concurrency.py:243-265`) expressed as a join predicate — a duplication that
  `test_w5_read_models.py` pays for with a set-equality test against the Python
  function.
"""

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import ColumnElement, and_, case, func, literal, literal_column, select
from sqlalchemy.orm import Session, aliased

from ...db import get_db, utc_now
from ...models import DeliveryProject, DeliveryProjectMember, DeliveryTask, User
from ...permissions import require_area
from ...routes import ok
from ...schemas import Envelope
from ..ids import MAX_PLATFORM_ID, MAX_PLATFORM_OFFSET, MIN_PLATFORM_ID, BoundedIdRoute
from . import authority as authz
from .hydrate import task_refs
from .routes import DELIVERY_ERROR_RESPONSES
from .schemas import (
    AgeBucket,
    ProjectRef,
    ReviewItem,
    ReviewList,
    ReviewSummary,
    SubmitterRef,
)

router = APIRouter(prefix="/api/v1/platform", tags=["Delivery"], route_class=BoundedIdRoute)

read_user = require_area("projects")

#: Membership alias, joined once and reused by every statement below so they can never
#: disagree about who may see a row.
_membership = aliased(DeliveryProjectMember)

#: **A SQL literal, deliberately not a bind parameter.** The proposed partial index
#: `ix_delivery_tasks_review_queue ... WHERE status = 'in_review'` can only be matched
#: when the planner can see the constant: under a *generic* prepared plan a bound
#: `$1` is opaque, so PostgreSQL cannot prove the row satisfies the index predicate and
#: falls back to a full scan plus sort. The value is a module constant with no user input
#: anywhere near it, so inlining it introduces no injection surface.
#: `test_the_queue_compares_status_against_a_sql_literal` pins this.
IN_REVIEW = literal_column("'in_review'")

#: The age buckets, lower bound inclusive and upper bound exclusive; the last one is
#: open-ended, which is what `max_seconds: null` says.
AGE_BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("under_1d", 0, 86_400),
    ("1d_to_3d", 86_400, 259_200),
    ("3d_to_7d", 259_200, 604_800),
    ("over_7d", 604_800, None),
)

#: Ordering by `count` alone is not deterministic, and an unbounded submitter list is a
#: second unbounded page; 50 is plenty for a filter control, and `submitters_total` makes
#: a capped list visibly capped.
MAX_SUBMITTERS = 50


def request_now(db: Session) -> datetime:
    """One request-time `now`, in the representation **this engine stores**.

    `utc_now()` is timezone-aware, but SQLite's `DateTime` keeps no offset: stored values
    come back naive UTC, so an aware bind both breaks the median's arithmetic and
    compares as a different string in the age-bucket predicates. PostgreSQL keeps the
    offset and wants the aware value. Matching the engine here is what makes the buckets
    mean the same thing on both.
    """
    now = utc_now()
    if db.get_bind().dialect.name == "sqlite":
        return now.replace(tzinfo=None)
    return now


def _elapsed_seconds(now: datetime, value: datetime) -> float:
    """Both values are UTC; only their `tzinfo` presence can differ across engines."""
    if (now.tzinfo is None) != (value.tzinfo is None):
        now, value = now.replace(tzinfo=None), value.replace(tzinfo=None)
    return (now - value).total_seconds()


def acceptance_predicate(user: User) -> ColumnElement[bool]:
    """`project_authority(...) in ("admin", "manager")`, as a SQL predicate.

    Written against the caller's **live** `users.role`, which the request has already
    loaded — the same asymmetry the write path has: authority re-reads the account tier,
    so a `viewer` holding a stale `kind='manager'` row resolves to `member` here and the
    row never enters the queue.
    """
    if user.role == "admin":
        return literal(True)
    if user.role == "manager":
        return _membership.kind == "manager"
    return literal(False)


def queue_scope(user: User, conditions: list):
    """The queue's FROM/JOIN/WHERE, shared by the page, the count, the summary and the
    submitters — so no two of them can authorize differently."""

    def scoped(statement):
        return (
            statement.select_from(DeliveryTask)
            .join(DeliveryProject, DeliveryProject.id == DeliveryTask.project_id)
            .outerjoin(
                _membership,
                and_(
                    _membership.project_id == DeliveryTask.project_id,
                    _membership.user_id == user.id,
                ),
            )
            .where(*conditions)
        )

    return scoped


def _queue_conditions(
    user: User,
    *,
    project_id: int | None,
    assignee_user_id: int | None,
    submitted_by_user_id: int | None,
) -> list:
    conditions = [DeliveryTask.status == IN_REVIEW, acceptance_predicate(user)]
    if project_id is not None:
        conditions.append(DeliveryTask.project_id == project_id)
    if assignee_user_id is not None:
        conditions.append(DeliveryTask.assignee_user_id == assignee_user_id)
    if submitted_by_user_id is not None:
        conditions.append(DeliveryTask.submitted_by_user_id == submitted_by_user_id)
    return conditions


def _summary(db: Session, scoped, user: User, now) -> ReviewSummary:
    """One aggregate statement plus one bounded median lookup, both over the **same**
    filtered, authorized set as `total` — so no number here moves with `limit`/`offset`.

    Nothing loads the set into Python: the counts and sums are SQL aggregates, and the
    median reads at most the two middle rows.
    """
    bucket_columns = []
    for _key, min_seconds, max_seconds in AGE_BUCKETS:
        # `submitted_at <= now - min` is "at least this old"; the upper bound is
        # exclusive, so the younger edge is a strict `>`.
        predicates = [DeliveryTask.submitted_at <= now - timedelta(seconds=min_seconds)]
        if max_seconds is not None:
            predicates.append(DeliveryTask.submitted_at > now - timedelta(seconds=max_seconds))
        bucket_columns.append(func.sum(case((and_(*predicates), 1), else_=0)))

    row = db.execute(
        scoped(
            select(
                func.count(),
                func.sum(DeliveryTask.weight),
                func.count(func.distinct(DeliveryTask.project_id)),
                func.sum(case((DeliveryTask.submitted_by_user_id == user.id, 1), else_=0)),
                func.sum(case((DeliveryTask.reopen_count > 0, 1), else_=0)),
                func.min(DeliveryTask.submitted_at),
                *bucket_columns,
            )
        )
    ).one()
    total = row[0] or 0
    buckets = [
        AgeBucket(
            key=key,
            min_seconds=min_seconds,
            max_seconds=max_seconds,
            count=row[6 + index] or 0,
        )
        for index, (key, min_seconds, max_seconds) in enumerate(AGE_BUCKETS)
    ]

    median_wait: int | None = None
    if total:
        # `LIMIT 1 OFFSET (n-1)//2` for an odd count, `LIMIT 2` from the same offset for
        # an even one: that window is exactly the one or two middle values, so the whole
        # median costs two rows instead of n.
        middle = db.scalars(
            scoped(select(DeliveryTask.submitted_at))
            .order_by(DeliveryTask.submitted_at.asc(), DeliveryTask.id.asc())
            .limit(1 if total % 2 else 2)
            .offset((total - 1) // 2)
        ).all()
        waits = [_elapsed_seconds(now, value) for value in middle if value is not None]
        if waits:
            median_wait = int(sum(waits) / len(waits))

    return ReviewSummary(
        total_weight=row[1] or 0,
        project_count=row[2] or 0,
        self_submitted_count=row[3] or 0,
        reopened_count=row[4] or 0,
        median_wait_seconds=median_wait,
        oldest_submitted_at=row[5],
        age_buckets=buckets,
    )


def _submitters(db: Session, scoped) -> tuple[list[SubmitterRef], int]:
    """Who has work waiting, over the authorized set under the `project_id` and
    `assignee_user_id` filters but **ignoring `submitted_by_user_id`**.

    Ignoring it is the point: a picker built from a list already narrowed by its own
    value could only ever offer the value that is already chosen.
    """
    rows = db.execute(
        scoped(
            select(
                DeliveryTask.submitted_by_user_id,
                User.username,
                User.display_name,
                func.count(),
            )
        )
        .join(User, User.id == DeliveryTask.submitted_by_user_id)
        .group_by(DeliveryTask.submitted_by_user_id, User.username, User.display_name)
        .order_by(func.count().desc(), DeliveryTask.submitted_by_user_id.asc())
        .limit(MAX_SUBMITTERS)
    ).all()
    total = (
        db.scalar(scoped(select(func.count(func.distinct(DeliveryTask.submitted_by_user_id)))))
        or 0
    )
    return (
        [
            SubmitterRef(user_id=row[0], username=row[1], display_name=row[2], count=row[3])
            for row in rows
        ],
        total,
    )


@router.get(
    "/reviews",
    response_model=Envelope[ReviewList],
    summary="Tasks awaiting acceptance, across every project this actor manages",
    responses=DELIVERY_ERROR_RESPONSES,
)
def list_reviews(
    project_id: int | None = Query(default=None, ge=MIN_PLATFORM_ID, le=MAX_PLATFORM_ID),
    assignee_user_id: int | None = Query(default=None, ge=MIN_PLATFORM_ID, le=MAX_PLATFORM_ID),
    submitted_by_user_id: int | None = Query(
        default=None, ge=MIN_PLATFORM_ID, le=MAX_PLATFORM_ID
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """Oldest waiting first. A `project_id` the caller lacks manager authority on yields
    an empty list, never a 404 that would confirm the project exists; an unknown or
    unauthorized `submitted_by_user_id` or `assignee_user_id` does the same."""
    # One request-time `now`, so the median, the oldest row and every age bucket agree
    # with each other instead of drifting across statements.
    now = request_now(db)
    conditions = _queue_conditions(
        user,
        project_id=project_id,
        assignee_user_id=assignee_user_id,
        submitted_by_user_id=submitted_by_user_id,
    )
    scoped = queue_scope(user, conditions)

    total = db.scalar(scoped(select(func.count()))) or 0
    rows = db.execute(
        scoped(
            select(
                DeliveryTask, DeliveryProject.id, DeliveryProject.slug, DeliveryProject.name
            )
        )
        # Total-ordered: `submitted_at` is never null on an `in_review` row, and `id`
        # breaks every tie.
        .order_by(DeliveryTask.submitted_at.asc(), DeliveryTask.id.asc())
        .limit(limit)
        .offset(offset)
    ).all()

    tasks = [row[0] for row in rows]
    # Every row in this queue sits in a project where the caller resolves to `admin` or
    # `manager` — that is what the predicate guarantees — so the authority the task
    # capabilities need is known without a further query.
    authority = "admin" if user.role == "admin" else "manager"
    # Cross-project, so the milestone lookup is by id alone: the ids come from tasks the
    # predicate above already admitted, and re-scoping them per project would cost one
    # query per project on the page.
    hydrated = task_refs(
        db, tasks, project_id=None, actor=authz.actor_of(user), authority=authority
    )
    items = [
        ReviewItem(
            task=task,
            project=ProjectRef(id=row[1], slug=row[2], name=row[3]),
            waiting_since=row[0].submitted_at,
        )
        for task, row in zip(hydrated, rows)
    ]
    submitters, submitters_total = _submitters(
        db,
        queue_scope(
            user,
            _queue_conditions(
                user,
                project_id=project_id,
                assignee_user_id=assignee_user_id,
                submitted_by_user_id=None,
            ),
        ),
    )
    return ok(
        ReviewList(
            items=items,
            total=total,
            summary=_summary(db, scoped, user, now),
            submitters=submitters,
            submitters_total=submitters_total,
        )
    )


def queue_statements(user: User) -> list:
    """The queue's page and count statements, for the SQL-literal regression. Kept beside
    the route so the test can never compile a hand-built copy that has drifted."""
    scoped = queue_scope(
        user,
        _queue_conditions(
            user, project_id=None, assignee_user_id=None, submitted_by_user_id=None
        ),
    )
    page = scoped(
        select(DeliveryTask, DeliveryProject.id, DeliveryProject.slug, DeliveryProject.name)
    ).order_by(DeliveryTask.submitted_at.asc(), DeliveryTask.id.asc())
    return [page, scoped(select(func.count()))]


__all__ = [
    "AGE_BUCKETS",
    "IN_REVIEW",
    "MAX_SUBMITTERS",
    "acceptance_predicate",
    "list_reviews",
    "queue_statements",
    "router",
]

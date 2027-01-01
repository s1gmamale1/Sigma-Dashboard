"""Delivery endpoints: projects, membership, milestones (§5, stage 1).

Reads take no locks and return `ETag` on every single-object read. Writes run
through `run_write` (§3), which owns the lock order, the idempotency receipt, the
bounded retry and the commit — a handler body here only decides and mutates.
"""

from typing import Protocol, Union

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from ...db import get_db
from ...models import (
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectIcon,
    DeliveryProjectMember,
    DeliveryRepoLink,
    DeliveryTask,
    User,
)
from ...permissions import require_area
from ..ids import MAX_PLATFORM_OFFSET, BoundedIdRoute
from ...routes import ok
from ...schemas import Envelope
from .concurrency import (
    ETAG_HEADER,
    require_current_version,
    project_authority_only,
    WriteContext,
    audit,
    count_project_managers,
    etag,
    not_found,
    parse_if_match,
    require_readable_project,
    run_write,
    versioned_delete,
    versioned_update,
    visible_project_ids,
)
from . import authority as authz
from .errors import DeliveryError
from .hydrate import user_refs
from .schemas import (
    ValidationErrorEnvelope,
    DeletedOut,
    DeliveryErrorEnvelope,
    HttpErrorEnvelope,
    IconActions,
    IconDetail,
    ManagerRef,
    MemberActions,
    MemberCandidate,
    MemberCandidateList,
    MemberCreate,
    MemberList,
    MemberListItem,
    MemberOut,
    MemberPatch,
    MilestoneActions,
    MilestoneCreate,
    MilestoneList,
    MilestoneListItem,
    MilestoneOut,
    MilestonePatch,
    MilestoneRollup,
    PortfolioActions,
    ProjectActions,
    ProjectCounts,
    ProjectCreate,
    ProjectDetail,
    ProjectList,
    ProjectOut,
    ProjectPatch,
    ProjectProgress,
    ProjectSummary,
    Ratio,
    RepoLinkActions,
    RepoLinkDetail,
    RepoLinkOut,
)

router = APIRouter(prefix="/api/v1/platform/projects", tags=["Delivery"], route_class=BoundedIdRoute)


def write_envelope(model: type, status_code: int = 200) -> dict:
    """OpenAPI `responses` for a write that returns `{data: <model>, meta, error}`.

    Writes cannot use `response_model`: `run_write` hands back a pre-built
    `JSONResponse`, because the stored idempotency receipt must be the exact body that
    was returned, so the body exists before the commit and FastAPI never re-validates
    it. Declaring the schema here documents the contract without changing one byte of
    the response or any header.
    """
    return {
        status_code: {
            "model": Envelope[model],
            "description": "Success. Carries `ETag`; a replay also carries `Idempotency-Replayed`.",
        },
        **DELIVERY_ERROR_RESPONSES,
    }


#: The coded refusals every delivery write can emit. Declaring them is what puts
#: `DeliveryErrorCode` into the published contract — without it the union exists only
#: in Python and a client has no generated type to branch on. Documentation only: the
#: runtime bodies and headers are unchanged, and the legacy `ErrorBody` is untouched.
DELIVERY_ERROR_RESPONSES: dict[int | str, dict] = {
    400: {"model": DeliveryErrorEnvelope, "description": "Malformed `If-Match` or `Idempotency-Key`."},
    # Two shapes really do arrive here, and OpenAPI selects a response schema by
    # **status**, so the generic one cannot stay "undeclared" beneath a coded
    # declaration: the coded `APPROVAL_REQUIRES_HUMAN_SESSION` (W6 §2.1 item 3) and the
    # generic refusals every `HTTPException` renders — a disabled account and a missing
    # or wrong CSRF token (`auth.py`), plus the password-change gate — whose
    # `HTTP_ERROR` is deliberately *not* a member of `DeliveryErrorCode`. Declaring only
    # the coded envelope published a schema those real bodies fail. Same union, same
    # reason as 422 below; declared once here, so every operation carries it.
    403: {
        "model": Union[HttpErrorEnvelope, DeliveryErrorEnvelope],
        "description": (
            "A generic authentication refusal (`HTTP_ERROR`: disabled account, CSRF, the "
            "password-change gate), or `APPROVAL_REQUIRES_HUMAN_SESSION` — a document "
            "decision needs a cookie session."
        ),
    },
    408: {
        "model": DeliveryErrorEnvelope,
        "description": "`DOCUMENT_UPLOAD_TIMEOUT` — the body did not finish arriving in time.",
    },
    409: {"model": DeliveryErrorEnvelope, "description": "Business conflict on a visible object."},
    412: {"model": DeliveryErrorEnvelope, "description": "`If-Match` is stale; see `details.current_version`."},
    413: {
        "model": DeliveryErrorEnvelope,
        "description": (
            "A size limit was breached: `REQUEST_TOO_LARGE`, `DOCUMENT_TOO_LARGE`, "
            "`DOCUMENT_REENCODE_TOO_LARGE` or `EXPORT_TOO_LARGE`. `details` names the limit."
        ),
    },
    415: {
        "model": DeliveryErrorEnvelope,
        "description": "`DOCUMENT_TYPE_UNSUPPORTED` — see `details.allowed_media_types`.",
    },
    # Two different shapes really do arrive here: pydantic's `VALIDATION_ERROR`
    # (unknown field, explicit null on a NOT NULL column, bad enum) and the coded
    # delivery refusals (`FIELD_NOT_PERMITTED`, `WEIGHT_INVALID`,
    # `MEMBER_ROLE_NOT_ELIGIBLE`). Declaring only one of them made real 422 bodies
    # fail validation against the published schema.
    422: {
        "model": Union[ValidationErrorEnvelope, DeliveryErrorEnvelope],
        "description": "Request validation, or a field this actor may not set.",
    },
    428: {"model": DeliveryErrorEnvelope, "description": "`If-Match` is required on this write."},
    503: {"model": DeliveryErrorEnvelope, "description": "Write-lock contention; retry after `Retry-After`."},
}

#: A paginated read's only coded refusal is query validation. Declaring it replaces
#: FastAPI's default `HTTPValidationError` (`{"detail": [...]}`), a shape this app never
#: emits: `main.safe_validation_errors` renders every 422 into the envelope, nesting the
#: entries under `error.details.errors`. Without this a client generating types off the
#: contract would branch on a key that never arrives.
QUERY_VALIDATION_RESPONSE: dict[int | str, dict] = {
    422: {
        "model": ValidationErrorEnvelope,
        "description": "Query validation: a bound on `limit`, `offset` or `q` was exceeded.",
    },
}

#: Reads gate on the area's read authority; writes on its write authority. The one
#: deliberate asymmetry (a `viewer` updating their own task) belongs to stage 2.
read_user = require_area("projects")
write_user = require_area("projects", write=True)


def _count(db: Session, model, *conditions) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*conditions)) or 0


def _project_out(project: DeliveryProject) -> ProjectOut:
    return ProjectOut.model_validate(project)


def _member_out(member: DeliveryProjectMember, user: User) -> MemberOut:
    return MemberOut(
        id=member.id,
        user_id=member.user_id,
        username=user.username,
        display_name=user.display_name,
        account_role=user.role,
        kind=member.kind,
        version=member.version,
        created_at=member.created_at,
    )


def _milestone_out(milestone: DeliveryMilestone) -> MilestoneOut:
    return MilestoneOut.model_validate(milestone)


# --------------------------------------------------------------------------- #
# Batched rollups for the W5 read models (plan §3.1, §3.4).
#
# Everything below is keyed on the **ids present in one page** and issued once per
# request. 50 projects x 6 aggregates would be 300 statements written per item;
# `my_authority` is the easiest of them to miss, because `project_authority` runs one
# membership query per project for every non-admin caller.
# --------------------------------------------------------------------------- #


def _manager_refs(db: Session, project_ids: list[int]) -> dict[int, list[ManagerRef]]:
    """`kind='manager'` rows joined to `users`, filtered to the account tiers that still
    carry manager authority — so the list matches what `project_authority` would resolve
    for those people rather than listing a stale row's holder as a manager."""
    rows = db.execute(
        select(
            DeliveryProjectMember.project_id,
            DeliveryProjectMember.id,
            DeliveryProjectMember.version,
            User.id,
            User.username,
            User.display_name,
        )
        .join(User, User.id == DeliveryProjectMember.user_id)
        .where(
            DeliveryProjectMember.project_id.in_(project_ids),
            DeliveryProjectMember.kind == "manager",
            User.role.in_(("admin", "manager")),
        )
        .order_by(DeliveryProjectMember.project_id, DeliveryProjectMember.id)
    ).all()
    found: dict[int, list[ManagerRef]] = {}
    for project_id, member_id, member_version, uid, username, display_name in rows:
        found.setdefault(project_id, []).append(
            ManagerRef(
                user_id=uid,
                username=username,
                display_name=display_name,
                member_id=member_id,
                member_version=member_version,
            )
        )
    return found


def _caller_membership_kinds(db: Session, user: User, project_ids: list[int]) -> dict[int, str]:
    """`{project_id: kind}` for the caller, over this page only.

    This single map is the input to `my_authority` for every item on the page. The
    manager-name lookup cannot stand in for it: that lookup returns `kind='manager'`
    rows, and the caller's own membership is very often `kind='member'`, which it would
    never see. Skipped entirely for a Global Admin, whose authority is `admin` on every
    project without a membership row.
    """
    if user.role == "admin":
        return {}
    rows = db.execute(
        select(DeliveryProjectMember.project_id, DeliveryProjectMember.kind).where(
            DeliveryProjectMember.user_id == user.id,
            DeliveryProjectMember.project_id.in_(project_ids),
        )
    ).all()
    return {project_id: kind for project_id, kind in rows}


def _authority_from_kind(user: User, kind: str | None) -> str:
    """`project_authority`'s rule (`concurrency.py:243-265`) against a batched `kind`."""
    if user.role == "admin":
        return "admin"
    if kind is None:
        return "none"
    if kind == "manager" and user.role in ("admin", "manager"):
        return "manager"
    return "member"


def _task_rollups(db: Session, project_ids: list[int]) -> dict[int, dict[str, int]]:
    """One pass over `delivery_tasks` yields `tasks`, `committed_tasks`, committed weight,
    accepted weight and accepted count per project.

    `CASE WHEN` rather than `FILTER`: SQLite has no `FILTER` clause on aggregates in the
    versions this app supports.
    """
    committed = DeliveryTask.committed.is_(True)
    accepted = and_(committed, DeliveryTask.status == "accepted")
    rows = db.execute(
        select(
            DeliveryTask.project_id,
            func.count(),
            func.sum(case((committed, 1), else_=0)),
            func.sum(case((committed, DeliveryTask.weight), else_=0)),
            func.sum(case((accepted, 1), else_=0)),
            func.sum(case((accepted, DeliveryTask.weight), else_=0)),
        )
        .where(DeliveryTask.project_id.in_(project_ids))
        .group_by(DeliveryTask.project_id)
    ).all()
    return {
        row[0]: {
            "tasks": row[1] or 0,
            "committed_tasks": row[2] or 0,
            "committed_weight": row[3] or 0,
            "accepted_tasks": row[4] or 0,
            "accepted_weight": row[5] or 0,
        }
        for row in rows
    }


def _grouped_count(db: Session, model, column, project_ids: list[int]) -> dict[int, int]:
    rows = db.execute(
        select(column, func.count()).where(column.in_(project_ids)).group_by(column)
    ).all()
    return {row[0]: row[1] or 0 for row in rows}


#: A milestone with no committed task. Not "complete": the empty-scope rule again.
_EMPTY_ROLLUP = MilestoneRollup(
    committed_weight=0,
    accepted_weight=0,
    committed_task_count=0,
    accepted_task_count=0,
    complete=False,
)


def _milestone_rollups(
    db: Session, project_id: int
) -> tuple[dict[int, MilestoneRollup], dict[int, int]]:
    """Per-milestone rollup **and** total task count, in one grouped query.

    The rollup's weights and counts are over the *committed* set, exactly as
    `read_progress` derives them; the total count beside them is what `milestone.delete`
    needs, because `MILESTONE_NOT_EMPTY` is about **all** tasks, not committed ones. So
    the committed filter moved out of the `WHERE` and into `CASE WHEN` — one query still,
    and `FILTER` is unavailable on SQLite.
    """
    committed = DeliveryTask.committed.is_(True)
    accepted = and_(committed, DeliveryTask.status == "accepted")
    rows = db.execute(
        select(
            DeliveryTask.milestone_id,
            func.count(),
            func.sum(case((committed, DeliveryTask.weight), else_=0)),
            func.sum(case((committed, 1), else_=0)),
            func.sum(case((accepted, DeliveryTask.weight), else_=0)),
            func.sum(case((accepted, 1), else_=0)),
        )
        .where(
            DeliveryTask.project_id == project_id,
            DeliveryTask.milestone_id.is_not(None),
        )
        .group_by(DeliveryTask.milestone_id)
    ).all()
    found: dict[int, MilestoneRollup] = {}
    task_counts: dict[int, int] = {}
    for milestone_id, total, committed_weight, committed_count, accepted_weight, accepted_count in rows:
        committed_weight = committed_weight or 0
        accepted_weight = accepted_weight or 0
        committed_count = committed_count or 0
        accepted_count = accepted_count or 0
        task_counts[milestone_id] = total or 0
        found[milestone_id] = MilestoneRollup(
            committed_weight=committed_weight,
            accepted_weight=accepted_weight,
            committed_task_count=committed_count,
            accepted_task_count=accepted_count,
            complete=(
                committed_count > 0
                and accepted_count == committed_count
                and accepted_weight == committed_weight
            ),
        )
    return found, task_counts


def _assigned_task_counts(
    db: Session, project_id: int, user_ids: list[int]
) -> dict[int, int]:
    """`member.delete`'s `MEMBER_HAS_TASKS` fact, for the whole members list in one query
    over `ix_delivery_tasks_assignee_status`."""
    rows = db.execute(
        select(DeliveryTask.assignee_user_id, func.count())
        .where(
            DeliveryTask.project_id == project_id,
            DeliveryTask.assignee_user_id.in_(sorted(set(user_ids))),
        )
        .group_by(DeliveryTask.assignee_user_id)
    ).all()
    return {row[0]: row[1] or 0 for row in rows}


def _project_progress(rollup: dict[str, int]) -> ProjectProgress:
    """`complete` with the same guard `read_progress` uses: zero committed units is
    **not** complete, and the ratio is never divided."""
    committed_tasks = rollup["committed_tasks"]
    return ProjectProgress(
        ratio=Ratio(numerator=rollup["accepted_weight"], denominator=rollup["committed_weight"]),
        complete=(
            committed_tasks > 0
            and rollup["accepted_tasks"] == committed_tasks
            and rollup["accepted_weight"] == rollup["committed_weight"]
        ),
    )



# --------------------------------------------------------------------------- #
# Capabilities (plan §6). `authorized` comes from `authority.authorize_*`, `eligible`
# from `authority.eligible_*`, and the two are combined **only** into a response.
# --------------------------------------------------------------------------- #


def portfolio_actions(user: User) -> PortfolioActions:
    return PortfolioActions(project_create=authz.auth_only(authz.authorize_project_create(authz.actor_of(user))))


def project_actions(user: User, authority: str) -> ProjectActions:
    allowed = authz.authorize_project_write(authz.actor_of(user), authority)
    return ProjectActions(
        project_update=authz.auth_only(allowed),
        member_add=authz.auth_only(allowed),
        milestone_create=authz.auth_only(allowed),
        task_create=authz.auth_only(allowed),
        scope_baseline_set=authz.auth_only(allowed),
        repo_link_create=authz.auth_only(allowed),
        icon_upload=authz.auth_only(allowed),
    )


def milestone_actions(user: User, authority: str, task_count: int) -> MilestoneActions:
    allowed = authz.authorize_project_write(authz.actor_of(user), authority)
    return MilestoneActions(
        milestone_update=authz.auth_only(allowed),
        milestone_delete=authz.full(allowed, authz.eligible_milestone_delete(task_count)),
    )


def member_actions(
    user: User, authority: str, kind: str, manager_count: int, assigned_task_count: int
) -> MemberActions:
    allowed = authz.authorize_project_write(authz.actor_of(user), authority)
    return MemberActions(
        member_update=authz.auth_only(allowed),
        member_delete=authz.full(
            allowed, authz.eligible_member_delete(kind, manager_count, assigned_task_count)
        ),
    )


def icon_actions(user: User, authority: str) -> IconActions:
    """`eligible` is existence, and the icon object is only published when the row is
    there — so an authorized caller is always eligible, exactly as for a repo link."""
    allowed = authz.authorize_project_write(authz.actor_of(user), authority)
    return IconActions(icon_delete=authz.full(allowed, None))


def _icon_detail(db: Session, user: User, authority: str, project_id: int) -> IconDetail | None:
    """The project header's `icon` field: metadata only, or `None` when there is none.

    The **columns are selected explicitly** and `data` is not among them (plan §3.2): a
    `db.get(DeliveryProjectIcon, ...)` would pull a megabyte of PNG into memory on every
    workspace load, for a read that only ever renders the metadata.
    """
    row = db.execute(
        select(
            DeliveryProjectIcon.version,
            DeliveryProjectIcon.width,
            DeliveryProjectIcon.height,
            DeliveryProjectIcon.byte_size,
            DeliveryProjectIcon.content_type,
            DeliveryProjectIcon.sha256,
            DeliveryProjectIcon.updated_at,
        ).where(DeliveryProjectIcon.project_id == project_id)
    ).first()
    if row is None:
        return None
    return IconDetail(
        version=row.version,
        width=row.width,
        height=row.height,
        byte_size=row.byte_size,
        content_type=row.content_type,
        sha256=row.sha256,
        updated_at=row.updated_at,
        allowed_actions=icon_actions(user, authority),
    )


def repo_link_actions(user: User, authority: str) -> RepoLinkActions:
    """`eligible` is existence, and the row is loaded by the detail read that carries
    this — so an authorized caller is always eligible."""
    allowed = authz.authorize_project_write(authz.actor_of(user), authority)
    return RepoLinkActions(repo_link_delete=authz.full(allowed, None))


# --------------------------------------------------------------------------- #
# Reads (§5.2)
# --------------------------------------------------------------------------- #


@router.get("", response_model=Envelope[ProjectList], summary="List delivery projects")
def list_projects(
    status: str | None = Query(default=None, pattern="^(active|archived)$"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """Admin sees every project; everybody else sees the ones they are a member of.

    A Project Manager with no membership on a project cannot tell it exists, so an
    unassigned manager's list is the same empty list a non-member user gets.
    """
    conditions = []
    visible = visible_project_ids(db, user)
    if visible is not None:
        if not visible:
            # The empty-list early return still builds `allowed_actions`: this is the
            # path a Project Manager with no assignments takes, and exactly the caller
            # who most needs to be told they may create one.
            return ok(
                ProjectList(items=[], total=0, allowed_actions=portfolio_actions(user))
            )
        conditions.append(DeliveryProject.id.in_(visible))
    if status is not None:
        conditions.append(DeliveryProject.status == status)
    total = _count(db, DeliveryProject, *conditions)
    rows = db.scalars(
        select(DeliveryProject)
        .where(*conditions)
        .order_by(DeliveryProject.created_at.desc(), DeliveryProject.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    if not rows:
        return ok(ProjectList(items=[], total=total, allowed_actions=portfolio_actions(user)))

    page_ids = [row.id for row in rows]
    kinds = _caller_membership_kinds(db, user, page_ids)
    member_counts = _grouped_count(db, DeliveryProjectMember, DeliveryProjectMember.project_id, page_ids)
    rollups = _task_rollups(db, page_ids)
    milestone_counts = _grouped_count(db, DeliveryMilestone, DeliveryMilestone.project_id, page_ids)
    managers = _manager_refs(db, page_ids)
    creators = user_refs(db, (row.created_by_user_id for row in rows))

    empty = {"tasks": 0, "committed_tasks": 0, "committed_weight": 0, "accepted_tasks": 0, "accepted_weight": 0}
    items = [
        ProjectSummary(
            **_project_out(row).model_dump(),
            my_authority=_authority_from_kind(user, kinds.get(row.id)),
            counts=ProjectCounts(
                milestones=milestone_counts.get(row.id, 0),
                tasks=rollups.get(row.id, empty)["tasks"],
                committed_tasks=rollups.get(row.id, empty)["committed_tasks"],
                members=member_counts.get(row.id, 0),
            ),
            progress=_project_progress(rollups.get(row.id, empty)),
            created_by=creators.get(row.created_by_user_id),
            managers=managers.get(row.id, []),
            allowed_actions=project_actions(user, _authority_from_kind(user, kinds.get(row.id))),
        )
        for row in rows
    ]
    return ok(ProjectList(items=items, total=total, allowed_actions=portfolio_actions(user)))


@router.get("/{project_id}", response_model=Envelope[ProjectDetail], summary="Read one delivery project")
def read_project(
    project_id: int,
    response: Response,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    project, authority = require_readable_project(db, user, project_id)
    link = db.scalar(select(DeliveryRepoLink).where(DeliveryRepoLink.project_id == project.id))
    detail = ProjectDetail(
        **_project_out(project).model_dump(),
        my_authority=authority,
        repo_link=None
        if link is None
        else RepoLinkDetail(
            **RepoLinkOut.model_validate(link).model_dump(),
            allowed_actions=repo_link_actions(user, authority),
        ),
        counts=ProjectCounts(
            milestones=_count(db, DeliveryMilestone, DeliveryMilestone.project_id == project.id),
            tasks=_count(db, DeliveryTask, DeliveryTask.project_id == project.id),
            committed_tasks=_count(
                db, DeliveryTask, DeliveryTask.project_id == project.id, DeliveryTask.committed.is_(True)
            ),
            members=_count(db, DeliveryProjectMember, DeliveryProjectMember.project_id == project.id),
        ),
        created_by=user_refs(db, [project.created_by_user_id]).get(project.created_by_user_id),
        managers=_manager_refs(db, [project.id]).get(project.id, []),
        icon=_icon_detail(db, user, authority, project.id),
        allowed_actions=project_actions(user, authority),
    )
    response.headers[ETAG_HEADER] = etag(project.version)
    return ok(detail)


@router.get("/{project_id}/members", response_model=Envelope[MemberList], summary="List project members")
def list_members(
    project_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    project, authority = require_readable_project(db, user, project_id)
    rows = db.execute(
        select(DeliveryProjectMember, User)
        .join(User, User.id == DeliveryProjectMember.user_id)
        .where(DeliveryProjectMember.project_id == project.id)
        .order_by(DeliveryProjectMember.id)
    ).all()
    # `member.delete`'s two refusals, batched: the manager floor is one count for the
    # whole project, and the assigned-task counts are one grouped query for the whole
    # list — the write re-counts the same things under its lock.
    manager_count = count_project_managers(db, project.id)
    assigned = _assigned_task_counts(db, project.id, [member.user_id for member, _ in rows])
    items = [
        MemberListItem(
            **_member_out(member, member_user).model_dump(),
            allowed_actions=member_actions(
                user, authority, member.kind, manager_count, assigned.get(member.user_id, 0)
            ),
        )
        for member, member_user in rows
    ]
    return ok(MemberList(items=items, total=len(items)))


@router.get(
    "/{project_id}/member-candidates",
    response_model=Envelope[MemberCandidateList],
    summary="List accounts this project may still add as members",
    responses=QUERY_VALIDATION_RESPONSE,
)
def list_member_candidates(
    project_id: int,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=MAX_PLATFORM_OFFSET),
    q: str | None = Query(default=None, max_length=160),
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """Who `POST /{project_id}/members` would accept — the picker behind that write.

    A Project Manager may add members but may **not** list accounts (that is admin-only),
    so without this read a manager has nobody to choose from. It is therefore gated
    exactly like `member.add` and not like the other reads on this router: the area's
    *write* authority, then `admin`/`manager` **object** authority, then the generic 404.
    A manager holding only `kind='member'`, a non-member and an unknown project are one
    indistinguishable refusal — a read that answered where the write refuses would
    disclose the project *and* a staff list.

    The filter mirrors `add_member`'s own checks: `users.active`, and no membership row on
    this project (the two things that make it answer 404 and 409 `ALREADY_MEMBER`). The
    exclusion is by *row*, so a stale `kind='manager'` row held by a `viewer` — which
    grants no authority — still removes its holder, because the write would still refuse.

    `q` is matched **in Python**, not in SQL: `ILIKE` folds case with whatever `lower()`
    the database happens to ship, which depends on the engine *and* its locale — SQLite's
    built-in is ASCII-only and PostgreSQL 17 in the `C` locale folds nothing above ASCII,
    so `élodie` would miss `Élodie Dupont` on both. `str.casefold()` on both sides is the
    same answer everywhere this app runs, which is what the screen's search box promises.
    """
    project, authority = require_readable_project(db, user, project_id)
    if not authz.authorize_project_write(authz.actor_of(user), authority):
        raise not_found()

    already_a_member = (
        select(DeliveryProjectMember.id)
        .where(
            DeliveryProjectMember.project_id == project.id,
            DeliveryProjectMember.user_id == User.id,
        )
        .exists()
    )
    conditions = [User.active.is_(True), ~already_a_member]
    # Only the columns the payload needs, plus `role` for `can_manage` — never
    # `password_hash` or the rest of the row.
    eligible = (
        select(User.id, User.username, User.display_name, User.role)
        .where(*conditions)
        .order_by(User.display_name, User.id)
    )
    # Whitespace-only is "no filter": a picker's search box sends the empty string on
    # every keystroke it undoes, and an empty term would match everyone anyway.
    term = (q or "").strip()
    if term:
        # Case folding happens here rather than in SQL (see the docstring). Both sides
        # go through `str.casefold()`, and `in` is a literal substring test, so `%`, `_`
        # and `\` are ordinary characters with no escaping to get wrong. The candidate
        # set is one project's slice of the account directory, loaded in the same
        # deterministic order the paged query uses, so the page below is the same list.
        needle = term.casefold()
        matches = [
            row
            for row in db.execute(eligible).all()
            if needle in row.username.casefold() or needle in row.display_name.casefold()
        ]
        total = len(matches)
        rows = matches[offset : offset + limit]
    else:
        # No term, so the database can count and page it.
        total = _count(db, User, *conditions)
        rows = db.execute(eligible.limit(limit).offset(offset)).all()
    items = [
        MemberCandidate(
            user_id=row.id,
            username=row.username,
            display_name=row.display_name,
            # The write's own predicate, so the flag cannot drift from what it accepts.
            can_manage=_eligible_for_manager(row),
        )
        for row in rows
    ]
    return ok(MemberCandidateList(items=items, total=total))


@router.get("/{project_id}/milestones", response_model=Envelope[MilestoneList], summary="List project milestones")
def list_milestones(
    project_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    """Unpaginated: a project's milestone count is bounded by human planning and the
    index returns it in one scan. Each item carries the committed-set rollup, computed in
    one grouped query, so the tab does not have to call `/progress` and re-match ids."""
    project, authority = require_readable_project(db, user, project_id)
    rows = db.scalars(
        select(DeliveryMilestone)
        .where(DeliveryMilestone.project_id == project.id)
        .order_by(DeliveryMilestone.sort_order, DeliveryMilestone.id)
    ).all()
    rollups, task_counts = _milestone_rollups(db, project.id)
    items = [
        MilestoneListItem(
            **_milestone_out(row).model_dump(),
            rollup=rollups.get(row.id, _EMPTY_ROLLUP),
            allowed_actions=milestone_actions(user, authority, task_counts.get(row.id, 0)),
        )
        for row in rows
    ]
    return ok(MilestoneList(items=items, total=len(items)))


# --------------------------------------------------------------------------- #
# Project writes (§5.3)
# --------------------------------------------------------------------------- #


@router.post(
    "",
    status_code=201,
    summary="Create a delivery project",
    responses=write_envelope(ProjectOut, 201),
)
def create_project(
    request: Request,
    payload: ProjectCreate,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    """The one lock-order exemption (§3.0.3): there is no project row to lock yet.

    The project, the creator's `kind='manager'` membership, the audit row and the
    idempotency receipt all land in one transaction, so the receipt cannot exist
    without the project or the project without the receipt.
    """

    def perform(ctx: WriteContext) -> tuple[int, ProjectOut]:
        taken = ctx.db.scalar(select(DeliveryProject.id).where(DeliveryProject.slug == payload.slug))
        if taken is not None:
            raise DeliveryError(409, "SLUG_TAKEN", "That project slug is already taken.")
        project = DeliveryProject(
            slug=payload.slug,
            name=payload.name,
            description=payload.description,
            status="active",
            created_by_user_id=ctx.actor.id,
            version=1,
            write_seq=0,
        )
        ctx.db.add(project)
        ctx.db.flush()
        ctx.db.add(
            DeliveryProjectMember(
                project_id=project.id,
                user_id=ctx.actor.id,
                kind="manager",
                added_by_user_id=ctx.actor.id,
                version=1,
            )
        )
        audit(
            ctx.db,
            ctx.actor,
            "delivery.project.created",
            f"delivery_project:{project.id}",
            {"slug": project.slug, "version_after": project.version},
            project_id=project.id,
        )
        ctx.db.flush()
        return 201, _project_out(project)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=None,
        idempotency="required",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.patch(
    "/{project_id}",
    summary="Update or archive a delivery project",
    responses=write_envelope(ProjectOut),
)
def patch_project(
    request: Request,
    project_id: int,
    payload: ProjectPatch,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, ProjectOut]:
        expected = parse_if_match(request)
        project = ctx.project
        assert project is not None
        require_current_version(project, expected)
        fields = payload.model_dump(exclude_unset=True)
        values: dict = {key: fields[key] for key in ("name", "description") if key in fields}
        if "status" in fields and fields["status"] is not None:
            new_status = fields["status"]
            # Re-asserting the current status is a **no-op for that field**, not a
            # conflict: a client editing a project sends the whole form back, so
            # `{name, status}` with an unchanged status must rename it rather than
            # 409. Only a real edge writes `status`/`archived_at`.
            if new_status != project.status:
                values["status"] = new_status
                values["archived_at"] = ctx.now if new_status == "archived" else None
        before = {"name": project.name, "status": project.status, "version_before": project.version}
        updated = versioned_update(ctx.db, DeliveryProject, project.id, expected, values, now=ctx.now)
        if updated is None:  # pragma: no cover - no guard predicate on this route
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.project.updated",
            f"delivery_project:{updated.id}",
            {**before, "fields": sorted(values), "version_after": updated.version},
            project_id=updated.id,
        )
        return 200, _project_out(updated)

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


# --------------------------------------------------------------------------- #
# Member writes (§5.3)
# --------------------------------------------------------------------------- #


class HasRole(Protocol):
    """Anything carrying an account tier — a `User`, or a row of selected columns."""

    role: str


def _eligible_for_manager(target: HasRole) -> bool:
    """"Only admin/manager accounts may hold manager" — the write-time half (§2.2)."""
    return target.role in ("admin", "manager")


def _load_member(ctx: WriteContext, member_id: int) -> tuple[DeliveryProjectMember, User]:
    """A member row of *this* project, re-read under the lock, with its account."""
    assert ctx.project is not None
    member = ctx.db.get(DeliveryProjectMember, member_id, populate_existing=True)
    if member is None or member.project_id != ctx.project.id:
        # A foreign member id must not confirm that it exists.
        raise not_found()
    target = ctx.db.get(User, member.user_id, populate_existing=True)
    if target is None:
        raise not_found()
    return member, target


def _member_user_id_for_lock(db: Session, project_id: int, member_id: int) -> list[int]:
    """Which `users` rows to lock first — advisory only, re-validated under the lock.

    Lock order (§3.0.1) needs the referenced account *before* the project, so the
    user id has to be known before any lock is taken. Nothing is decided on this
    read: `_load_member` re-reads the row after the locks and re-checks everything.
    """
    user_id = db.scalar(
        select(DeliveryProjectMember.user_id).where(
            DeliveryProjectMember.id == member_id, DeliveryProjectMember.project_id == project_id
        )
    )
    return [] if user_id is None else [int(user_id)]


@router.post(
    "/{project_id}/members",
    status_code=201,
    summary="Add a project member",
    responses=write_envelope(MemberOut, 201),
)
def add_member(
    request: Request,
    project_id: int,
    payload: MemberCreate,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, MemberOut]:
        assert ctx.project is not None
        target = ctx.db.get(User, payload.user_id, populate_existing=True)
        if target is None or not target.active:
            # An unknown or inactive account is a generic 404: the actor learns nothing.
            raise not_found()
        if payload.kind == "manager" and not _eligible_for_manager(target):
            raise DeliveryError(
                422,
                "MEMBER_ROLE_NOT_ELIGIBLE",
                "Only admin or manager accounts may hold project-manager membership.",
                {"user_id": target.id, "account_role": target.role},
            )
        existing = ctx.db.scalar(
            select(DeliveryProjectMember.id).where(
                DeliveryProjectMember.project_id == ctx.project.id,
                DeliveryProjectMember.user_id == target.id,
            )
        )
        if existing is not None:
            raise DeliveryError(409, "ALREADY_MEMBER", "That user is already a member of this project.")
        member = DeliveryProjectMember(
            project_id=ctx.project.id,
            user_id=target.id,
            kind=payload.kind,
            added_by_user_id=ctx.actor.id,
            version=1,
        )
        ctx.db.add(member)
        ctx.db.flush()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.member.added",
            f"delivery_project_member:{member.id}",
            {"user_id": target.id, "kind": member.kind, "version_after": member.version},
            project_id=ctx.project.id,
        )
        return 201, _member_out(member, target)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        user_ids=[payload.user_id],
        idempotency="required",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.patch(
    "/{project_id}/members/{member_id}",
    summary="Change a member's project role",
    responses=write_envelope(MemberOut),
)
def patch_member(
    request: Request,
    project_id: int,
    member_id: int,
    payload: MemberPatch,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, MemberOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        member, target = _load_member(ctx, member_id)
        require_current_version(member, expected)
        if payload.kind == "manager" and not _eligible_for_manager(target):
            raise DeliveryError(
                422,
                "MEMBER_ROLE_NOT_ELIGIBLE",
                "Only admin or manager accounts may hold project-manager membership.",
                {"user_id": target.id, "account_role": target.role},
            )
        if (
            member.kind == "manager"
            and payload.kind == "member"
            and count_project_managers(ctx.db, ctx.project.id) <= 1
        ):
            # Re-counted under the lock: two concurrent demotions would both pass a
            # pre-lock count and leave the project managerless.
            raise DeliveryError(
                409, "LAST_MANAGER", "A project must keep at least one manager.", {"managers": 1}
            )
        before = member.kind
        updated = versioned_update(
            ctx.db,
            DeliveryProjectMember,
            member.id,
            expected,
            {"kind": payload.kind},
            extra_where=(DeliveryProjectMember.project_id == ctx.project.id,),
            now=ctx.now,
        )
        if updated is None:  # pragma: no cover - project mismatch already 404s above
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.member.updated",
            f"delivery_project_member:{updated.id}",
            {
                "user_id": target.id,
                "from_kind": before,
                "to_kind": updated.kind,
                "version_before": expected,
                "version_after": updated.version,
            },
            project_id=ctx.project.id,
        )
        return 200, _member_out(updated, target)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        user_ids=_member_user_id_for_lock(db, project_id, member_id),
        idempotency="optional",
        body=payload,
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


@router.delete(
    "/{project_id}/members/{member_id}",
    summary="Remove a project member",
    responses=write_envelope(DeletedOut),
)
def delete_member(
    request: Request,
    project_id: int,
    member_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, DeletedOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        member, target = _load_member(ctx, member_id)
        require_current_version(member, expected)
        if member.kind == "manager" and count_project_managers(ctx.db, ctx.project.id) <= 1:
            raise DeliveryError(
                409, "LAST_MANAGER", "A project must keep at least one manager.", {"managers": 1}
            )
        held = _count(
            ctx.db,
            DeliveryTask,
            DeliveryTask.project_id == ctx.project.id,
            DeliveryTask.assignee_user_id == member.user_id,
        )
        if held:
            raise DeliveryError(
                409,
                "MEMBER_HAS_TASKS",
                "Reassign this member's tasks before removing them.",
                {"tasks": held},
            )
        removed = versioned_delete(
            ctx.db,
            DeliveryProjectMember,
            member.id,
            expected,
            extra_where=(DeliveryProjectMember.project_id == ctx.project.id,),
        )
        if not removed:  # pragma: no cover - project mismatch already 404s above
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.member.removed",
            f"delivery_project_member:{member_id}",
            {"user_id": target.id, "kind": member.kind, "version_before": expected},
            project_id=ctx.project.id,
        )
        return 200, DeletedOut(deleted=True)

    return run_write(
        request=request,
        db=db,
        actor=user,
        perform=perform,
        project_id=project_id,
        user_ids=_member_user_id_for_lock(db, project_id, member_id),
        idempotency="optional",
        # No authorization beyond the project authority above; stated so that
        # `grep route_authorize` finds every write and none can omit it.
        route_authorize=project_authority_only,
    )


# --------------------------------------------------------------------------- #
# Milestone writes (§5.3)
# --------------------------------------------------------------------------- #


def _milestone_title_taken(db: Session, project_id: int, title: str, *, exclude_id: int | None = None) -> bool:
    conditions = [DeliveryMilestone.project_id == project_id, DeliveryMilestone.title == title]
    if exclude_id is not None:
        conditions.append(DeliveryMilestone.id != exclude_id)
    return db.scalar(select(DeliveryMilestone.id).where(*conditions)) is not None


@router.post(
    "/{project_id}/milestones",
    status_code=201,
    summary="Create a milestone",
    responses=write_envelope(MilestoneOut, 201),
)
def create_milestone(
    request: Request,
    project_id: int,
    payload: MilestoneCreate,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, MilestoneOut]:
        assert ctx.project is not None
        if _milestone_title_taken(ctx.db, ctx.project.id, payload.title):
            raise DeliveryError(
                409, "MILESTONE_TITLE_TAKEN", "That milestone title is already used in this project."
            )
        milestone = DeliveryMilestone(
            project_id=ctx.project.id,
            title=payload.title,
            description=payload.description,
            due_date=payload.due_date,
            sort_order=payload.sort_order,
            status="open",
            version=1,
        )
        ctx.db.add(milestone)
        ctx.db.flush()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.milestone.created",
            f"delivery_milestone:{milestone.id}",
            {"title": milestone.title, "version_after": milestone.version},
            project_id=ctx.project.id,
        )
        return 201, _milestone_out(milestone)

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


@router.patch(
    "/{project_id}/milestones/{milestone_id}",
    summary="Update a milestone",
    responses=write_envelope(MilestoneOut),
)
def patch_milestone(
    request: Request,
    project_id: int,
    milestone_id: int,
    payload: MilestonePatch,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, MilestoneOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        milestone = ctx.db.get(DeliveryMilestone, milestone_id, populate_existing=True)
        if milestone is None or milestone.project_id != ctx.project.id:
            raise not_found()
        require_current_version(milestone, expected)
        values = payload.model_dump(exclude_unset=True)
        if "title" in values and values["title"] is not None and _milestone_title_taken(
            ctx.db, ctx.project.id, values["title"], exclude_id=milestone.id
        ):
            raise DeliveryError(
                409, "MILESTONE_TITLE_TAKEN", "That milestone title is already used in this project."
            )
        values = {key: value for key, value in values.items() if not (key != "due_date" and value is None)}
        before = {"title": milestone.title, "status": milestone.status, "version_before": milestone.version}
        updated = versioned_update(
            ctx.db,
            DeliveryMilestone,
            milestone.id,
            expected,
            values,
            extra_where=(DeliveryMilestone.project_id == ctx.project.id,),
            now=ctx.now,
        )
        if updated is None:  # pragma: no cover - project mismatch already 404s above
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.milestone.updated",
            f"delivery_milestone:{updated.id}",
            {**before, "fields": sorted(values), "version_after": updated.version},
            project_id=ctx.project.id,
        )
        return 200, _milestone_out(updated)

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


@router.delete(
    "/{project_id}/milestones/{milestone_id}",
    summary="Delete an empty milestone",
    responses=write_envelope(DeletedOut),
)
def delete_milestone(
    request: Request,
    project_id: int,
    milestone_id: int,
    user: User = Depends(write_user),
    db: Session = Depends(get_db),
):
    def perform(ctx: WriteContext) -> tuple[int, DeletedOut]:
        assert ctx.project is not None
        expected = parse_if_match(request)
        milestone = ctx.db.get(DeliveryMilestone, milestone_id, populate_existing=True)
        if milestone is None or milestone.project_id != ctx.project.id:
            raise not_found()
        require_current_version(milestone, expected)
        held = _count(ctx.db, DeliveryTask, DeliveryTask.milestone_id == milestone.id)
        if held:
            raise DeliveryError(
                409, "MILESTONE_NOT_EMPTY", "Move or delete this milestone's tasks first.", {"tasks": held}
            )
        title = milestone.title
        removed = versioned_delete(
            ctx.db,
            DeliveryMilestone,
            milestone.id,
            expected,
            extra_where=(DeliveryMilestone.project_id == ctx.project.id,),
        )
        if not removed:  # pragma: no cover - project mismatch already 404s above
            raise not_found()
        audit(
            ctx.db,
            ctx.actor,
            "delivery.milestone.deleted",
            f"delivery_milestone:{milestone_id}",
            {"title": title, "version_before": expected},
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

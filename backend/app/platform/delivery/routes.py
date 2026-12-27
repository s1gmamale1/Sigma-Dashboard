"""Delivery endpoints: projects, membership, milestones (§5, stage 1).

Reads take no locks and return `ETag` on every single-object read. Writes run
through `run_write` (§3), which owns the lock order, the idempotency receipt, the
bounded retry and the commit — a handler body here only decides and mutates.
"""

from typing import Union

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...db import get_db
from ...models import (
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryRepoLink,
    DeliveryTask,
    User,
)
from ...permissions import require_area
from ..ids import BoundedIdRoute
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
from .errors import DeliveryError
from .schemas import (
    ValidationErrorEnvelope,
    DeletedOut,
    DeliveryErrorEnvelope,
    MemberCreate,
    MemberList,
    MemberOut,
    MemberPatch,
    MilestoneCreate,
    MilestoneList,
    MilestoneOut,
    MilestonePatch,
    ProjectCounts,
    ProjectCreate,
    ProjectDetail,
    ProjectList,
    ProjectOut,
    ProjectPatch,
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
    409: {"model": DeliveryErrorEnvelope, "description": "Business conflict on a visible object."},
    412: {"model": DeliveryErrorEnvelope, "description": "`If-Match` is stale; see `details.current_version`."},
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
# Reads (§5.2)
# --------------------------------------------------------------------------- #


@router.get("", response_model=Envelope[ProjectList], summary="List delivery projects")
def list_projects(
    status: str | None = Query(default=None, pattern="^(active|archived)$"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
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
            return ok(ProjectList(items=[], total=0))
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
    return ok(ProjectList(items=[_project_out(row) for row in rows], total=total))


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
        repo_link=RepoLinkOut.model_validate(link) if link is not None else None,
        counts=ProjectCounts(
            milestones=_count(db, DeliveryMilestone, DeliveryMilestone.project_id == project.id),
            tasks=_count(db, DeliveryTask, DeliveryTask.project_id == project.id),
            committed_tasks=_count(
                db, DeliveryTask, DeliveryTask.project_id == project.id, DeliveryTask.committed.is_(True)
            ),
            members=_count(db, DeliveryProjectMember, DeliveryProjectMember.project_id == project.id),
        ),
    )
    response.headers[ETAG_HEADER] = etag(project.version)
    return ok(detail)


@router.get("/{project_id}/members", response_model=Envelope[MemberList], summary="List project members")
def list_members(
    project_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    project, _ = require_readable_project(db, user, project_id)
    rows = db.execute(
        select(DeliveryProjectMember, User)
        .join(User, User.id == DeliveryProjectMember.user_id)
        .where(DeliveryProjectMember.project_id == project.id)
        .order_by(DeliveryProjectMember.id)
    ).all()
    items = [_member_out(member, member_user) for member, member_user in rows]
    return ok(MemberList(items=items, total=len(items)))


@router.get("/{project_id}/milestones", response_model=Envelope[MilestoneList], summary="List project milestones")
def list_milestones(
    project_id: int,
    user: User = Depends(read_user),
    db: Session = Depends(get_db),
) -> Envelope:
    project, _ = require_readable_project(db, user, project_id)
    rows = db.scalars(
        select(DeliveryMilestone)
        .where(DeliveryMilestone.project_id == project.id)
        .order_by(DeliveryMilestone.sort_order, DeliveryMilestone.id)
    ).all()
    return ok(MilestoneList(items=[_milestone_out(row) for row in rows], total=len(rows)))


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


def _eligible_for_manager(target: User) -> bool:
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

"""Typed request and response models for the delivery API.

Requests subclass the Built `StrictModel` (`extra="forbid"`), so an unknown field
is a 422 and never silently ignored. `write_seq` appears nowhere: it is a lock,
not a concurrency token, and is never serialized or accepted (§2.1).
"""

from datetime import date, datetime
from typing import Literal

from pydantic import Field, field_validator

from ...schemas import StrictModel, UserRole

ProjectStatus = Literal["active", "archived"]
MemberKind = Literal["manager", "member"]
MilestoneStatus = Literal["open", "closed"]
ProjectAuthority = Literal["admin", "manager", "member", "none"]

#: A slug is a stable URL key, so it is constrained at the edge rather than by a CHECK.
SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]{1,79}$"


def _blank_to_error(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value.strip()


# --------------------------------------------------------------------------- #
# Responses
# --------------------------------------------------------------------------- #


class ProjectOut(StrictModel):
    id: int
    slug: str
    name: str
    description: str
    status: ProjectStatus
    created_by_user_id: int
    archived_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime


class ProjectCounts(StrictModel):
    milestones: int
    tasks: int
    committed_tasks: int
    members: int


class RepoLinkOut(StrictModel):
    id: int
    provider: str
    provider_repo_id: str
    provider_repo_name: str | None
    version: int
    created_at: datetime


class ProjectDetail(ProjectOut):
    """A single project read: the row plus what the caller may do with it."""

    my_authority: ProjectAuthority
    repo_link: RepoLinkOut | None = None
    counts: ProjectCounts


class ProjectList(StrictModel):
    items: list[ProjectOut]
    total: int


class MemberOut(StrictModel):
    id: int
    user_id: int
    username: str
    display_name: str
    #: The *account* tier, independent of `kind` in both directions (§4.3 rule 6).
    account_role: UserRole
    kind: MemberKind
    version: int
    created_at: datetime


class MemberList(StrictModel):
    items: list[MemberOut]
    total: int


class MilestoneOut(StrictModel):
    id: int
    project_id: int
    title: str
    description: str
    due_date: date | None
    sort_order: int
    status: MilestoneStatus
    version: int
    created_at: datetime
    updated_at: datetime


class MilestoneList(StrictModel):
    items: list[MilestoneOut]
    total: int


class DeletedOut(StrictModel):
    deleted: bool


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #


class ProjectCreate(StrictModel):
    slug: str = Field(pattern=SLUG_PATTERN, max_length=80)
    name: str = Field(min_length=1, max_length=180)
    description: str = Field(default="", max_length=20000)

    _name_not_blank = field_validator("name")(_blank_to_error)


class ProjectPatch(StrictModel):
    """Every field optional; an empty body is a no-op update that still bumps `version`."""

    name: str | None = Field(default=None, min_length=1, max_length=180)
    description: str | None = Field(default=None, max_length=20000)
    status: ProjectStatus | None = None

    _name_not_blank = field_validator("name")(lambda value: value if value is None else _blank_to_error(value))


class MemberCreate(StrictModel):
    user_id: int = Field(gt=0)
    kind: MemberKind = "member"


class MemberPatch(StrictModel):
    kind: MemberKind


class MilestoneCreate(StrictModel):
    title: str = Field(min_length=1, max_length=180)
    description: str = Field(default="", max_length=20000)
    due_date: date | None = None
    sort_order: int = Field(default=0, ge=0, le=100000)

    _title_not_blank = field_validator("title")(_blank_to_error)


class MilestonePatch(StrictModel):
    title: str | None = Field(default=None, min_length=1, max_length=180)
    description: str | None = Field(default=None, max_length=20000)
    due_date: date | None = None
    sort_order: int | None = Field(default=None, ge=0, le=100000)
    status: MilestoneStatus | None = None

    _title_not_blank = field_validator("title")(lambda value: value if value is None else _blank_to_error(value))

"""Typed request and response models for the delivery API.

Requests subclass the Built `StrictModel` (`extra="forbid"`), so an unknown field
is a 422 and never silently ignored. `write_seq` appears nowhere: it is a lock,
not a concurrency token, and is never serialized or accepted (§2.1).
"""

from datetime import date, datetime
from typing import Any, ClassVar, Literal

from pydantic import Field, field_validator, model_validator

from ...schemas import DeliveryErrorCode, StrictModel, UserRole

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


class DeliveryErrorBody(StrictModel):
    """`error` on a coded delivery refusal. The legacy `ErrorBody` is untouched: its
    `code` stays a plain string, because generic 401/403/404 responses deliberately
    carry `HTTP_ERROR` and legacy routes emit codes that are not in this union."""

    #: The frozen union, exported through OpenAPI so a client can branch on it.
    code: DeliveryErrorCode
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class DeliveryErrorEnvelope(StrictModel):
    """The `{data, meta, error}` envelope as a coded delivery refusal renders it.

    Declared for OpenAPI only — nothing constructs it at runtime, so no response body
    and no header changes. `main.error_response` still builds the one real envelope.
    """

    data: None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    error: DeliveryErrorBody


class ValidationErrorBody(StrictModel):
    """`error` on an ordinary request-validation 422, which is not a delivery code."""

    code: Literal["VALIDATION_ERROR"]
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ValidationErrorEnvelope(StrictModel):
    """The envelope `main.validation_exception_handler` returns. OpenAPI only."""

    data: None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    error: ValidationErrorBody


class NullRejectingPatch(StrictModel):
    """A PATCH body where `None` means *omitted*, never "set this column to null".

    Every optional PATCH field has to be `T | None` so it can default to "not sent",
    which also makes an explicit JSON `null` validate — and that null would then reach
    a NOT NULL column as a bind parameter and surface as a 500. Fields listed in
    `NON_NULLABLE` are refused with a 422 when they are *sent* as null; a field that
    is genuinely nullable in the schema (`due_date`, `milestone_id`,
    `assignee_user_id`) is left out of the list, because clearing it is a real edit.
    """

    NON_NULLABLE: ClassVar[tuple[str, ...]] = ()

    @model_validator(mode="after")
    def _reject_explicit_nulls(self):
        offending = sorted(
            name
            for name in self.model_fields_set
            if name in self.NON_NULLABLE and getattr(self, name) is None
        )
        if offending:
            raise ValueError(f"these fields must not be null: {', '.join(offending)}")
        return self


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


class ProjectPatch(NullRejectingPatch):
    """Every field optional; an empty body is a no-op update that still bumps `version`."""

    NON_NULLABLE: ClassVar[tuple[str, ...]] = ("name", "description", "status")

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


class MilestonePatch(NullRejectingPatch):
    #: `due_date` is genuinely nullable: sending null clears the date.
    NON_NULLABLE: ClassVar[tuple[str, ...]] = ("title", "description", "sort_order", "status")

    title: str | None = Field(default=None, min_length=1, max_length=180)
    description: str | None = Field(default=None, max_length=20000)
    due_date: date | None = None
    sort_order: int | None = Field(default=None, ge=0, le=100000)
    status: MilestoneStatus | None = None

    _title_not_blank = field_validator("title")(lambda value: value if value is None else _blank_to_error(value))


# --------------------------------------------------------------------------- #
# Stage 2: tasks, scope, progress, repo links, activity.
# --------------------------------------------------------------------------- #

TaskStatus = Literal["todo", "in_progress", "in_review", "accepted"]
#: The two edges a `PATCH` may drive. Everything else is submit/accept/reopen.
PatchableTaskStatus = Literal["todo", "in_progress"]
ScopeEventKind = Literal[
    "baseline_set", "task_committed", "task_uncommitted", "weight_changed", "task_removed", "reopened"
]
RepoProvider = Literal["github"]

#: `ck_delivery_task_weight` is the backstop; the API refuses out-of-range first.
MAX_TASK_WEIGHT = 1000


class TaskOut(StrictModel):
    id: int
    project_id: int
    milestone_id: int | None
    title: str
    description: str
    weight: int
    committed: bool
    assignee_user_id: int | None
    status: TaskStatus
    submitted_by_user_id: int | None
    submitted_at: datetime | None
    accepted_by_user_id: int | None
    accepted_at: datetime | None
    reopen_count: int
    version: int
    created_at: datetime
    updated_at: datetime


class TaskList(StrictModel):
    items: list[TaskOut]
    total: int


class TaskCreate(StrictModel):
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=20000)
    #: Out-of-range weight is 422 `WEIGHT_INVALID`, raised by the handler rather than
    #: by pydantic, because the plan names a stable code for it.
    weight: int
    milestone_id: int | None = None
    assignee_user_id: int | None = None

    _title_not_blank = field_validator("title")(_blank_to_error)


class TaskPatch(NullRejectingPatch):
    """One route, two field sets: object authority decides which (§4.3).

    `title`, `weight`, `milestone_id` and `assignee_user_id` are manager-only; a
    member-authority assignee may send `description` and `status` and nothing else.
    """

    #: `milestone_id` and `assignee_user_id` stay nullable: null unassigns.
    NON_NULLABLE: ClassVar[tuple[str, ...]] = ("title", "description", "weight", "status")

    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=20000)
    weight: int | None = None
    milestone_id: int | None = None
    assignee_user_id: int | None = None
    status: PatchableTaskStatus | None = None

    _title_not_blank = field_validator("title")(lambda value: value if value is None else _blank_to_error(value))


MANAGER_ONLY_TASK_FIELDS = ("title", "weight", "milestone_id", "assignee_user_id")


class NoteBody(StrictModel):
    note: str = Field(default="", max_length=2000)


class ReasonBody(StrictModel):
    """`reopen` and `uncommit` demand a reason: scope history has to stay honest."""

    reason: str = Field(min_length=1, max_length=2000)

    _reason_not_blank = field_validator("reason")(_blank_to_error)


class OptionalReasonBody(StrictModel):
    reason: str = Field(default="", max_length=2000)


class ScopeEventOut(StrictModel):
    id: int
    project_id: int
    task_id: int | None
    task_title: str | None
    kind: ScopeEventKind
    actor_user_id: int
    from_weight: int | None
    to_weight: int | None
    from_status: str | None
    to_status: str | None
    committed_weight_after: int
    reason: str
    created_at: datetime


class ActivityList(StrictModel):
    items: list[ScopeEventOut]
    total: int


class BaselineOut(StrictModel):
    id: int
    project_id: int
    sequence: int
    committed_weight: int
    committed_task_count: int
    task_ids: list[int]
    reason: str
    created_by_user_id: int
    created_at: datetime


class BaselineCreated(StrictModel):
    baseline: BaselineOut
    project: ProjectOut


class RepoLinkCreate(StrictModel):
    provider: RepoProvider
    #: The provider's *immutable* id, as text. GitHub node ids are strings, not ints.
    provider_repo_id: str = Field(min_length=1, max_length=64)
    provider_repo_name: str | None = Field(default=None, max_length=200)

    _id_not_blank = field_validator("provider_repo_id")(_blank_to_error)


class Ratio(StrictModel):
    """Two integers, never a float and never a percentage. The client formats it."""

    numerator: int
    denominator: int


class ProgressBaseline(StrictModel):
    sequence: int
    committed_weight: int
    committed_task_count: int
    created_at: datetime


class ScopeDelta(StrictModel):
    weight: int
    task_count: int


class ScopeChanges(StrictModel):
    total: int
    committed_weight_added: int
    committed_weight_removed: int
    weight_changed_count: int
    last_at: datetime | None


class ReopenedTask(StrictModel):
    task_id: int
    count: int
    last_at: datetime


class Reopens(StrictModel):
    total: int
    tasks: list[ReopenedTask]


class UncommittedScope(StrictModel):
    task_count: int
    weight: int


class MilestoneProgress(StrictModel):
    milestone_id: int
    committed_weight: int
    accepted_weight: int
    committed_task_count: int
    accepted_task_count: int
    complete: bool


class ProgressOut(StrictModel):
    """Derived at read time. Nothing stored, nothing cached, nothing settable."""

    project_id: int
    committed_weight: int
    accepted_weight: int
    committed_task_count: int
    accepted_task_count: int
    ratio: Ratio
    complete: bool
    baseline: ProgressBaseline | None
    original_baseline: ProgressBaseline | None
    scope_delta: ScopeDelta | None
    scope_changes: ScopeChanges
    reopens: Reopens
    uncommitted: UncommittedScope
    milestones: list[MilestoneProgress]

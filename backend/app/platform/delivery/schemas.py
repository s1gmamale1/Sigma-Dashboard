"""Typed request and response models for the delivery API.

Everything here subclasses `PlatformModel` — the Built `StrictModel` (`extra="forbid"`,
so an unknown field is a 422 and never silently ignored) plus the rule that every
datetime leaves the API carrying an explicit UTC offset on SQLite as well as on
PostgreSQL. `write_seq` appears nowhere: it is a lock, not a concurrency token, and is
never serialized or accepted (§2.1).
"""

from datetime import date, datetime
from typing import Any, ClassVar, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from ...schemas import DeliveryErrorCode, PlatformModel, UserRole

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


class DeliveryErrorBody(PlatformModel):
    """`error` on a coded delivery refusal. The legacy `ErrorBody` is untouched: its
    `code` stays a plain string, because generic 401/403/404 responses deliberately
    carry `HTTP_ERROR` and legacy routes emit codes that are not in this union."""

    #: The frozen union, exported through OpenAPI so a client can branch on it.
    code: DeliveryErrorCode
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class DeliveryErrorEnvelope(PlatformModel):
    """The `{data, meta, error}` envelope as a coded delivery refusal renders it.

    Declared for OpenAPI only — nothing constructs it at runtime, so no response body
    and no header changes. `main.error_response` still builds the one real envelope.
    """

    data: None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    error: DeliveryErrorBody


class HttpErrorBody(PlatformModel):
    """`error` on a *generic* refusal — the one `main.http_exception_handler` builds.

    Every `HTTPException` on this surface is flattened to `code="HTTP_ERROR"` with an
    empty `details`, which is deliberate for 401/403/404: a disabled account, a missing
    or wrong CSRF token and the password-change gate must not be told apart by a code.
    `HTTP_ERROR` is therefore **not** a member of `DeliveryErrorCode`, so a published
    schema naming only the coded envelope is one those real bodies fail to validate
    against — which is exactly what this model exists to fix at 403.
    """

    code: Literal["HTTP_ERROR"]
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class HttpErrorEnvelope(PlatformModel):
    """The envelope a generic refusal renders. OpenAPI only — nothing constructs it."""

    data: None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    error: HttpErrorBody


class ValidationErrorBody(PlatformModel):
    """`error` on an ordinary request-validation 422, which is not a delivery code."""

    code: Literal["VALIDATION_ERROR"]
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ValidationErrorEnvelope(PlatformModel):
    """The envelope `main.validation_exception_handler` returns. OpenAPI only."""

    data: None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    error: ValidationErrorBody


class NullRejectingPatch(PlatformModel):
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


class Ratio(PlatformModel):
    """Two integers, never a float and never a percentage. The client formats it."""

    numerator: int
    denominator: int


# --------------------------------------------------------------------------- #
# Capabilities (plan §6.1) — authority computed server-side.
#
# **Explicit required properties, not `dict[str, ActionState]`.** A string-keyed dict
# types the *values* but leaves arbitrary keys valid, so removing or renaming
# `project.create` would not be a compile error in `web/` (r5 minor 2). One model per
# object, with every key a required field, is what makes a dropped key fail the generated
# types. The dotted names stay the wire format: each field carries the dotted alias and
# FastAPI serializes by alias, so the JSON is unchanged from the plan's examples.
# --------------------------------------------------------------------------- #


class ActionState(PlatformModel):
    """One capability.

    - `authorized` — may this actor perform this action on this object: role, area,
      project authority, assignment. **Never** depends on the object's status.
    - `eligible` — would it succeed against this object's **current state**. `null` means
      "not decidable at read time", because the outcome depends on the request body a
      read does not have; the write's own error is the answer and the UI must not pretend
      otherwise.
    - `reason` — when `eligible` is `false`, the exact stable `error.code` the write would
      return. **An unauthorized action never carries a reason**: `authorized: false`
      always comes with `reason: null`, so "you are not a manager here" and "this is not
      actionable" are not distinguishable beyond what `my_authority` already says.
    """

    authorized: bool
    eligible: bool | None
    reason: DeliveryErrorCode | None


def _capability(alias: str) -> Any:
    """A required capability field published under its dotted wire name."""
    return Field(alias=alias, serialization_alias=alias)


class CapabilityModel(PlatformModel):
    """Aliased by the dotted key, but still constructible by field name in Python."""

    model_config = ConfigDict(extra="forbid", from_attributes=True, populate_by_name=True)


class PortfolioActions(CapabilityModel):
    """The collection's own capability. It lives in a **typed `data` field, never
    `meta`**: `Envelope.meta` is an unrestricted `dict[str, Any]` that generates as
    `[key: string]: unknown`, so a capability placed there would get no field-level
    typing and no drift protection."""

    project_create: ActionState = _capability("project.create")


class ProjectActions(CapabilityModel):
    """Everything on this object is authorization-only: each outcome turns on a value in
    the request body (a slug or title collision, the requested `status`, `user_id`,
    `kind`, weight, assignee, or the committed task-id set a baseline compares)."""

    project_update: ActionState = _capability("project.update")
    member_add: ActionState = _capability("member.add")
    milestone_create: ActionState = _capability("milestone.create")
    task_create: ActionState = _capability("task.create")
    scope_baseline_set: ActionState = _capability("scope.baseline_set")
    repo_link_create: ActionState = _capability("repo_link.create")
    #: The image bytes are the body, so no read can say whether they would be accepted.
    icon_upload: ActionState = _capability("icon.upload")


class MilestoneActions(CapabilityModel):
    milestone_update: ActionState = _capability("milestone.update")
    milestone_delete: ActionState = _capability("milestone.delete")


class MemberActions(CapabilityModel):
    member_update: ActionState = _capability("member.update")
    member_delete: ActionState = _capability("member.delete")


class TaskActions(CapabilityModel):
    task_update: ActionState = _capability("task.update")
    task_submit: ActionState = _capability("task.submit")
    task_accept: ActionState = _capability("task.accept")
    task_reopen: ActionState = _capability("task.reopen")
    task_commit: ActionState = _capability("task.commit")
    task_uncommit: ActionState = _capability("task.uncommit")


class RepoLinkActions(CapabilityModel):
    repo_link_delete: ActionState = _capability("repo_link.delete")


class IconActions(CapabilityModel):
    """`icon.delete` lives on the **icon**, not on the project, because the icon object
    only exists when there is a row to delete — exactly like `repo_link.delete`.
    `icon.upload` is on the project instead: it is the one that must be published when
    there is no icon at all."""

    icon_delete: ActionState = _capability("icon.delete")


class UserRef(PlatformModel):
    """A person named on a read, from `users.username` / `users.display_name` only.

    Never a password, a session or an account flag: the W5 reads inherit the existing
    allowlist discipline rather than widening it.
    """

    user_id: int
    username: str
    display_name: str


class ManagerRef(UserRef):
    """A project manager, addressable without a second call.

    `member_version` is here because `PATCH`/`DELETE` on a member take `If-Match`
    against the **membership's** version, not the project's — `member_id` alone would
    still force a `GET /members` before any change (plan §3.2).
    """

    member_id: int
    member_version: int


class MilestoneRef(PlatformModel):
    id: int
    title: str


class ProjectOut(PlatformModel):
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


class ProjectCounts(PlatformModel):
    milestones: int
    tasks: int
    committed_tasks: int
    members: int


class RepoLinkOut(PlatformModel):
    id: int
    provider: str
    provider_repo_id: str
    provider_repo_name: str | None
    version: int
    created_at: datetime


class RepoLinkDetail(RepoLinkOut):
    """The repo link as the project detail read returns it.

    `repo_link.delete` is published **on the link**, not on the project, because the
    delete names the link in its path: `DELETE /{project_id}/repo-link/{repo_link_id}`.
    """

    allowed_actions: RepoLinkActions


class IconOut(PlatformModel):
    """The icon's **metadata**, never its bytes (plan §7.3).

    `version` is the icon row's own replacement counter — 1 on the first upload, +1 per
    replacement — which is what lets a client tell a new icon from a cached one. It is
    **not** a concurrency token: `PUT` and `DELETE` take `If-Match` against the *project*
    version, and `GET /icon`'s `ETag` is the project version too (§7.1).
    """

    version: int
    width: int
    height: int
    byte_size: int
    content_type: str
    sha256: str
    updated_at: datetime


class IconDetail(IconOut):
    """The icon as the project header read returns it. The bytes are never loaded for
    this read — the metadata columns are selected on their own."""

    allowed_actions: IconActions


class IconUploaded(PlatformModel):
    """`PUT /icon`'s payload: the stored icon plus the project whose `version` the same
    write bumped, which is the `If-Match` a client's next write must carry."""

    icon: IconOut
    project: ProjectOut


class ProjectProgress(PlatformModel):
    """The portfolio's per-project progress, derived exactly as `/progress` derives it.

    Screens key completion on `complete`, **never** on the ratio: 60000/60001 rounds to
    100.00 % and is not complete, and zero committed units is "nothing committed", not
    "everything accepted".
    """

    ratio: Ratio
    complete: bool


class ProjectDetail(ProjectOut):
    """A single project read: the row plus what the caller may do with it."""

    my_authority: ProjectAuthority
    repo_link: RepoLinkDetail | None = None
    counts: ProjectCounts
    #: `delivery_projects.created_by_user_id` → `users` (plan §3.2).
    created_by: UserRef | None
    #: `kind='manager'` rows whose account tier still carries manager authority.
    managers: list[ManagerRef]
    #: `null` when the project has no icon (plan §3.2). The image itself is served by
    #: `GET /{project_id}/icon`; this read never touches `delivery_project_icons.data`.
    icon: IconDetail | None
    allowed_actions: ProjectActions


class ProjectSummary(ProjectOut):
    """A portfolio item: the row plus the four batched rollups of plan §3.1."""

    my_authority: ProjectAuthority
    counts: ProjectCounts
    progress: ProjectProgress
    created_by: UserRef | None
    managers: list[ManagerRef]
    allowed_actions: ProjectActions


class ProjectList(PlatformModel):
    items: list[ProjectSummary]
    total: int
    #: **Required**, so every return path builds it — explicitly including the empty-list
    #: early return for a caller whose visible set is empty. That path is the one a
    #: Project Manager with no assignments takes, and it is exactly the caller who most
    #: needs to be told they may create a project: an absent map there would hide the
    #: "New project" control from the only person who can use it.
    allowed_actions: PortfolioActions


class MemberOut(PlatformModel):
    id: int
    user_id: int
    username: str
    display_name: str
    #: The *account* tier, independent of `kind` in both directions (§4.3 rule 6).
    account_role: UserRole
    kind: MemberKind
    version: int
    created_at: datetime


class MemberListItem(MemberOut):
    """A membership as the members list reads it. The writes keep returning the plain
    `MemberOut`, so no write response owes a capability map."""

    allowed_actions: MemberActions


class MemberList(PlatformModel):
    items: list[MemberListItem]
    total: int


class MemberCandidate(PlatformModel):
    """An account `POST /{project_id}/members` would accept right now.

    Exactly four fields: who the account is, plus the one thing the "add member" control
    has to decide — whether this account may be given `kind='manager'`. Deliberately
    **not** `account_role`, and never `active` or `must_change_password`: an inactive
    account is simply absent from the list, and the account tier is a directory fact the
    platform otherwise reserves to `admin`, so this read publishes only the single
    question about it a project manager may ask.

    `can_manage` is `_eligible_for_manager` itself, the predicate the write uses, so a
    candidate offered as manageable is one the write accepts as a manager.
    """

    user_id: int
    username: str
    display_name: str
    can_manage: bool


class MemberCandidateList(PlatformModel):
    """`total` is the count **after** `q` and the membership exclusion, before the page —
    so a picker can show "5 of 120 shown" without a second call."""

    items: list[MemberCandidate]
    total: int


class MilestoneOut(PlatformModel):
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


class MilestoneRollup(PlatformModel):
    """The same numbers `/progress` derives per milestone, over the committed set.

    A milestone with no committed task reports zeros and `complete: false`, matching the
    empty-scope rule.
    """

    committed_weight: int
    accepted_weight: int
    committed_task_count: int
    accepted_task_count: int
    complete: bool


class MilestoneListItem(MilestoneOut):
    """A milestone as the Milestones tab reads it, so the tab need not call `/progress`
    and re-match ids client-side."""

    rollup: MilestoneRollup
    allowed_actions: MilestoneActions


class MilestoneList(PlatformModel):
    items: list[MilestoneListItem]
    total: int


class DeletedOut(PlatformModel):
    deleted: bool


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #


class ProjectCreate(PlatformModel):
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


class MemberCreate(PlatformModel):
    user_id: int = Field(gt=0)
    kind: MemberKind = "member"


class MemberPatch(PlatformModel):
    kind: MemberKind


class MilestoneCreate(PlatformModel):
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


class TaskOut(PlatformModel):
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


class TaskRefs(TaskOut):
    """A task with its four id columns resolved, via the §3.0 batch lookups."""

    assignee: UserRef | None
    submitted_by: UserRef | None
    accepted_by: UserRef | None
    milestone: MilestoneRef | None
    allowed_actions: TaskActions
    #: The statuses this actor may move this task to **from its current status**. `[]`
    #: for an `in_review` or `accepted` task: neither has an outgoing `PATCH` edge.
    allowed_status_targets: list[TaskStatus]
    #: The fields this actor may edit on **this** task now — authority's list, minus
    #: `weight` once committed and `status` when no target is reachable.
    editable_fields: list[str]


class TaskList(PlatformModel):
    items: list[TaskRefs]
    total: int


#: The three orderings the board may ask for. `id` stays the default so no W4 caller
#: changes behaviour (plan §3.5).
TaskOrder = Literal["id", "board", "review_age"]


class TaskCreate(PlatformModel):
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


class NoteBody(PlatformModel):
    note: str = Field(default="", max_length=2000)


class ReasonBody(PlatformModel):
    """`reopen` and `uncommit` demand a reason: scope history has to stay honest."""

    reason: str = Field(min_length=1, max_length=2000)

    _reason_not_blank = field_validator("reason")(_blank_to_error)


class OptionalReasonBody(PlatformModel):
    reason: str = Field(default="", max_length=2000)


class ScopeEventOut(PlatformModel):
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


class ScopeEventItem(ScopeEventOut):
    """A scope event with its actor named — `delivery_scope_events.actor_user_id` →
    `users`, hydrated by the single batched lookup. `task_title` is already on the row
    (the snapshot column that keeps a `SET NULL` row readable)."""

    actor: UserRef | None


class ActivityList(PlatformModel):
    items: list[ScopeEventItem]
    total: int


class TaskDetail(TaskRefs):
    """Task detail: the hydrated row plus its own scope-change and reopen story.

    `history` is `delivery_scope_events` filtered to `task_id = :task_id`, newest first.
    **Baseline events are excluded by construction**: `baseline_set` rows are written
    with `task_id = NULL` because a baseline is a project-level event. Task detail gets
    its baseline context from `GET /{project_id}/progress` and
    `GET /{project_id}/activity?kind=baseline_set`, not from this list — widening the
    filter would pull unbounded project-wide rows into one task's list and could not use
    `ix_delivery_scope_events_task`.
    """

    history: list[ScopeEventItem]
    history_total: int


class BaselineOut(PlatformModel):
    id: int
    project_id: int
    sequence: int
    committed_weight: int
    committed_task_count: int
    task_ids: list[int]
    reason: str
    created_by_user_id: int
    created_at: datetime


class BaselineCreated(PlatformModel):
    baseline: BaselineOut
    project: ProjectOut


class RepoLinkCreate(PlatformModel):
    provider: RepoProvider
    #: The provider's *immutable* id, as text. GitHub node ids are strings, not ints.
    provider_repo_id: str = Field(min_length=1, max_length=64)
    provider_repo_name: str | None = Field(default=None, max_length=200)

    _id_not_blank = field_validator("provider_repo_id")(_blank_to_error)


class ProgressBaseline(PlatformModel):
    sequence: int
    committed_weight: int
    committed_task_count: int
    created_at: datetime
    #: `delivery_scope_baselines.created_by_user_id`, hydrated (plan §3.3).
    created_by: UserRef | None


class ScopeDelta(PlatformModel):
    weight: int
    task_count: int


class ScopeChanges(PlatformModel):
    total: int
    committed_weight_added: int
    committed_weight_removed: int
    weight_changed_count: int
    last_at: datetime | None


class ReopenedTask(PlatformModel):
    task_id: int
    count: int
    last_at: datetime
    #: `delivery_scope_events.task_title` — the snapshot column that exists precisely so
    #: a `SET NULL` row stays readable. Without it the reopen panel shows bare task ids.
    task_title: str | None


class Reopens(PlatformModel):
    total: int
    tasks: list[ReopenedTask]


class UncommittedScope(PlatformModel):
    task_count: int
    weight: int


class MilestoneProgress(PlatformModel):
    milestone_id: int
    committed_weight: int
    accepted_weight: int
    committed_task_count: int
    accepted_task_count: int
    complete: bool


class StatusBreakdown(PlatformModel):
    """One row of `by_status`. Always present for every status, including zeros."""

    status: TaskStatus
    task_count: int
    #: Every task's weight at this status, committed or not.
    weight: int
    #: Only the committed ones — the slice that moves the ratio's denominator.
    committed_weight: int


class AcceptedTrendPoint(PlatformModel):
    week_start: date
    accepted_weight: int


class ProgressOut(PlatformModel):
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
    #: One entry per status in `DELIVERY_TASK_STATUSES` order, always all four, derived
    #: from the same single task scan — no extra query.
    by_status: list[StatusBreakdown]
    #: Weekly **cumulative** committed weight of tasks *currently* accepted, bucketed by
    #: `accepted_at` (ISO week, Monday, UTC). At most the last 12 weeks ending with the
    #: current week, and never starting before the week of `delivery_projects.created_at`.
    #: The last point equals `ratio.numerator`.
    #:
    #: **A reopen removes that task from the whole series**, not just from the week it was
    #: reopened in: `reopen` clears `accepted_at`, so the task has no bucket at all and
    #: every cumulative point drops by its weight. The series answers "what is accepted
    #: now, and when was it accepted", never "what was accepted as of that week".
    accepted_trend: list[AcceptedTrendPoint]


# --------------------------------------------------------------------------- #
# The Reviews queue (plan §4) — the one cross-project read.
# --------------------------------------------------------------------------- #


class ProjectRef(PlatformModel):
    """The owning project of a queue row, from the page query's own join."""

    id: int
    slug: str
    name: str


class ReviewItem(PlatformModel):
    task: TaskRefs
    project: ProjectRef
    #: `delivery_tasks.submitted_at` — the same column, named for the screen. No new
    #: source: a task is only in this queue because it was submitted.
    waiting_since: datetime


class AgeBucket(PlatformModel):
    """Lower bound inclusive, upper bound exclusive; the last `max_seconds` is `null`."""

    key: Literal["under_1d", "1d_to_3d", "3d_to_7d", "over_7d"]
    min_seconds: int
    max_seconds: int | None
    count: int


class ReviewSummary(PlatformModel):
    """Aggregates over **the same filtered, authorized set as `total`** — independent of
    `limit` and `offset`, so paging never changes a number on the screen.

    Computed as SQL aggregates, never by loading the set into Python, and against **one**
    request-time `now` so every bucket and the median agree with each other.
    """

    total_weight: int
    project_count: int
    self_submitted_count: int
    #: Rows whose task has been reopened at least once (`reopen_count > 0`).
    reopened_count: int
    #: `null` when the set is empty. With an even count it is the mean of the two middle
    #: values, rounded down.
    median_wait_seconds: int | None
    oldest_submitted_at: datetime | None
    age_buckets: list[AgeBucket]


class SubmitterRef(UserRef):
    count: int


class ReviewList(PlatformModel):
    items: list[ReviewItem]
    total: int
    summary: ReviewSummary
    #: The submitters present in the authorized set under the `project_id` and
    #: `assignee_user_id` filters but **ignoring `submitted_by_user_id`** — otherwise the
    #: control that sets that filter could only ever offer the value already chosen.
    #: Ordered by `count` descending then `user_id`, capped at 50.
    submitters: list[SubmitterRef]
    #: The uncapped distinct submitter count, so a capped list is visibly capped.
    submitters_total: int

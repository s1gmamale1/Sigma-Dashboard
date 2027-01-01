from datetime import date, datetime, timezone
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

# The HR sheet's 5 Status values, plus off_day (Viper writes the literal "OFF DAY"
# into the sheet for scheduled days off — Sundays and declared offs).
AttendanceStatus = Literal["on_time", "late", "late_15", "no_show", "absent", "off_day"]
ChaseState = Literal["none", "needs_chase", "chased", "resolved"]
GoalStatus = Literal["active", "overdue", "done", "paused"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


def utc_aware(value: datetime) -> datetime:
    """A stored datetime as an *aware* UTC instant.

    Every `DateTime(timezone=True)` column in this schema holds UTC, but only PostgreSQL
    hands it back with a `tzinfo`: SQLite stores no zone and its driver returns naive
    values, so one and the same row renders as `2026-12-28T09:00:00+00:00` on PG17 and
    `2026-12-28T09:00:00` on SQLite — and a browser reads the second as **local time**,
    which is how a timestamp came out hours wrong in the UI (`primitives.tsx:224`).
    A naive value is therefore interpreted as what it already is: UTC.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def ensure_utc(value: Any) -> Any:
    """`utc_aware` applied through dicts, lists and tuples; everything else is returned
    unchanged.

    The isinstance order is load-bearing: `datetime` is a subclass of `date`, so a plain
    date (`shift_date`, `due_date`, `period_start`) has to fall through untouched and
    keep rendering as a bare `YYYY-MM-DD`. It carries no time of day, so there is no
    instant for an offset to qualify.
    """
    if isinstance(value, datetime):
        return utc_aware(value)
    if isinstance(value, dict):
        return {key: ensure_utc(item) for key, item in value.items()}
    if isinstance(value, list):
        return [ensure_utc(item) for item in value]
    if isinstance(value, tuple):
        return tuple(ensure_utc(item) for item in value)
    return value


class PlatformModel(StrictModel):
    """`StrictModel` plus: every datetime leaves the API with an explicit UTC offset.

    Applied once, on the base class, rather than per field: the platform surface has ~45
    response models and a list of annotated fields fails open — the two fields the W5
    contract test missed were both found that way. A field-level validator also reaches
    datetimes nested in `dict[str, Any]` payloads, which a column type could not.

    **Platform only, on purpose.** The legacy `/api/v1` responses and the Viper contract
    keep rendering exactly what they always rendered; `StrictModel` is shared with them
    and is deliberately left alone. Handwritten platform payloads that are not models
    (`platform/read_routes.py`) call `ensure_utc` directly instead.
    """

    @field_validator("*", mode="after")
    @classmethod
    def _datetimes_carry_utc(cls, value: Any) -> Any:
        return ensure_utc(value)


class ErrorBody(StrictModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


DataT = TypeVar("DataT")


class Envelope(StrictModel, Generic[DataT]):
    """Standard response envelope used by every endpoint.

    On success, `data` holds the typed payload and `error` is `null`. On failure,
    `data` is `null` and `error` carries a machine-readable `code` plus a `message`.
    `meta` carries optional pagination/context (e.g. `week_start`, `week_end`).
    """

    data: DataT | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    error: ErrorBody | None = None


class IdResult(StrictModel):
    """Minimal acknowledgement returned by write endpoints that only confirm an id."""

    id: int


class SheetSyncResult(StrictModel):
    """Outcome of a Google Sheet attendance sync run."""

    # None only in the degraded case where the failed run itself could not be persisted
    # (e.g. severe DB write contention) — the endpoint still returns 200 with status "failed".
    id: int | None = None
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_message: str | None = None


UserRole = Literal["admin", "manager", "viewer"]

# Frozen union of every stable `error.code` a delivery route can emit, exported
# through OpenAPI so a client branches on the code instead of string-matching the
# message. Generic refusals (401/403/404) deliberately keep `HTTP_ERROR`.
DeliveryErrorCode = Literal[
    # Protocol (400/409/412/428)
    "IF_MATCH_REQUIRED",
    "IF_MATCH_INVALID",
    "IDEMPOTENCY_KEY_REQUIRED",
    "IDEMPOTENCY_KEY_INVALID",
    "IDEMPOTENCY_KEY_REUSED",
    "IDEMPOTENCY_IN_PROGRESS",
    "VERSION_CONFLICT",
    # Business conflicts on objects the actor can already see (409/422)
    "SLUG_TAKEN",
    "INVALID_TRANSITION",
    "ALREADY_MEMBER",
    "MEMBER_ROLE_NOT_ELIGIBLE",
    "LAST_MANAGER",
    "MEMBER_HAS_TASKS",
    "MILESTONE_TITLE_TAKEN",
    "MILESTONE_NOT_EMPTY",
    "ASSIGNEE_NOT_MEMBER",
    "FIELD_NOT_PERMITTED",
    "WEIGHT_INVALID",
    "WEIGHT_IMMUTABLE",
    "SCOPE_UNCHANGED",
    "CANNOT_UNCOMMIT_ACCEPTED",
    "BASELINE_UNCHANGED",
    "SELF_ACCEPTANCE_FORBIDDEN",
    "TASK_NOT_IN_REVIEW",
    "PROJECT_ALREADY_LINKED",
    "REPO_ALREADY_LINKED",
    # Project icons (§7.5). All 422 except `ICON_TOO_LARGE`, which is 413 — the refusal
    # is about the request's size, not its content. Every one of them fires only on a
    # project the actor can already write, so none discloses existence. The codes are
    # `backend/app/icons.py`'s; this union is where they enter the published contract.
    "ICON_EMPTY",
    "ICON_TOO_LARGE",
    "ICON_UNSUPPORTED_FORMAT",
    "ICON_INVALID_IMAGE",
    "ICON_DIMENSIONS_EXCEEDED",
    "ICON_ANIMATED",
    # 408: the body did not finish arriving inside the route's read deadline, so the
    # request was never complete enough to judge and nothing was stored.
    "ICON_UPLOAD_TIMEOUT",
    # Documents (W6 §11). Every one of them fires on an object the actor can already
    # read or write, so none discloses existence. The generic refusals this surface
    # also produces — 401, the generic 403/404 and the 500 — deliberately stay outside
    # this union, because they carry `HTTP_ERROR` and `INTERNAL_ERROR` instead.
    #
    # 403 — authentication, not authority: a decision route reached with a bearer JWT.
    "APPROVAL_REQUIRES_HUMAN_SESSION",
    # 408 — the body never finished arriving, so there was nothing to judge.
    "DOCUMENT_UPLOAD_TIMEOUT",
    # 409 — business conflicts on a visible document, revision or export.
    "DOCUMENT_ARCHIVED",
    "DOCUMENT_NOT_ARCHIVED",
    "DOCUMENT_REVISION_LIMIT_REACHED",
    "REVISION_NOT_LATEST",
    "REVISION_ALREADY_DECIDED",
    "REVISION_ALREADY_LATEST",
    "SELF_APPROVAL_FORBIDDEN",
    "REVISION_SEQUENCE_CONFLICT",
    "EXPORT_EMPTY",
    # 413 — a size limit, named by the limit that was breached and never by the payload.
    "DOCUMENT_TOO_LARGE",
    "REQUEST_TOO_LARGE",
    "DOCUMENT_REENCODE_TOO_LARGE",
    "EXPORT_TOO_LARGE",
    # 415 — the declared media type is outside the six families documents accept.
    "DOCUMENT_TYPE_UNSUPPORTED",
    # 422 — the bytes, or the multipart envelope, were refused.
    "DOCUMENT_REJECTED",
    "MULTIPART_INVALID",
    # Legacy `delete_user`, refusing on delivery history it must not erase (§2.0)
    "USER_HAS_DELIVERY_HISTORY",
    # Contention, not conflict (503)
    "WRITE_CONFLICT_RETRY",
]


class LoginRequest(StrictModel):
    username: str = Field(min_length=1, max_length=120, examples=["admin"])
    password: str = Field(min_length=1, max_length=300, examples=["your-admin-password"])


class LoginResponse(StrictModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    username: str
    display_name: str
    role: UserRole
    must_change_password: bool


class MeOut(StrictModel):
    """The signed-in user plus the role's permission map (drives frontend gating)."""

    username: str
    display_name: str
    role: UserRole
    permissions: dict[str, list[str]]
    must_change_password: bool


class ChangePasswordRequest(StrictModel):
    current_password: str = Field(min_length=1, max_length=300)
    new_password: str = Field(min_length=6, max_length=300)


class UserOut(StrictModel):
    id: int
    username: str
    display_name: str
    role: UserRole
    active: bool
    must_change_password: bool
    last_login_at: datetime | None
    created_at: datetime


class UserCreate(StrictModel):
    username: str = Field(min_length=1, max_length=120, examples=["cody"])
    display_name: str = Field(min_length=1, max_length=160, examples=["Cody"])
    role: UserRole = "viewer"
    temp_password: str = Field(min_length=6, max_length=300)
    # A freshly created account defaults to forcing a password change on first login.
    must_change_password: bool = True


class UserUpdate(StrictModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=160)
    role: UserRole | None = None
    active: bool | None = None


class ResetPasswordRequest(StrictModel):
    temp_password: str = Field(min_length=6, max_length=300)
    must_change_password: bool = True


class UserDeleted(StrictModel):
    id: int


class PersonOut(StrictModel):
    id: int
    slug: str
    display_name: str
    active: bool
    sort_order: int


class AttendanceOut(StrictModel):
    id: int
    person: PersonOut
    shift_date: date
    check_in_at: datetime | None
    check_out_at: datetime | None
    status: AttendanceStatus
    minutes_late: int
    chase_state: ChaseState
    notes: str | None


class AttendanceCell(StrictModel):
    date: date
    status: AttendanceStatus | Literal["missing"]
    check_in_at: datetime | None = None
    check_out_at: datetime | None = None


class AttendanceHistoryRow(StrictModel):
    person: PersonOut
    cells: list[AttendanceCell]


class WeeklySummaryRow(StrictModel):
    person: PersonOut
    on_time: int
    late: int
    late_15: int
    no_show: int
    absent: int


class ChasePatchRequest(StrictModel):
    chase_state: ChaseState = Field(examples=["chased"])


class ViperPersonRef(StrictModel):
    slug: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=160)


class ViperAttendanceUpsert(StrictModel):
    person: ViperPersonRef
    shift_date: date = Field(examples=["2026-06-03"])
    check_in_at: datetime | None = Field(default=None, examples=["2026-06-03T18:02:00+05:00"])
    check_out_at: datetime | None = None
    status: AttendanceStatus | None = Field(default=None, examples=["late_15"])
    chase_state: ChaseState = "none"
    notes: str | None = None


class ViperReportUpsert(StrictModel):
    person: ViperPersonRef
    report_date: date
    summary: str = Field(min_length=1)
    extras: str | None = None
    rating: int | None = Field(default=None, ge=0, le=100)
    missing: bool = False
    source_topic: str | None = None


class ReportOut(StrictModel):
    id: int
    person: PersonOut
    report_date: date
    summary: str
    extras: str | None
    rating: int | None
    missing: bool
    source_topic: str | None
    assignments: list[str] = Field(default_factory=list)


class RatingPoint(StrictModel):
    date: date
    rating: int


class PerformanceRow(StrictModel):
    person: PersonOut
    # WHAT — output
    average_rating: float | None
    report_completion_rate: float
    missing_days: int
    assignment_count: int
    top_accomplishment: str | None = None
    rating_trend: list[RatingPoint] = Field(default_factory=list)
    # HOW — work pattern
    avg_check_in: str | None = None
    avg_check_out: str | None = None
    on_time_count: int = 0
    late_count: int = 0
    late15_count: int = 0
    no_show_count: int = 0
    absent_count: int = 0
    attendance_days: int = 0
    punctuality_rate: float = 0.0
    compensates: bool = False
    avg_hours: float | None = None
    # Composite (server-computed)
    composite_grade: str = "Under"
    composite_score: int = 0


class ViperEvaluationUpsert(StrictModel):
    person: ViperPersonRef
    period_start: date
    period_end: date
    grade: Literal["Over", "Good", "Average", "Under"]
    what: str = ""
    how: str = ""
    why: str = ""
    composite_score: int | None = Field(default=None, ge=0, le=100)


class EvaluationOut(StrictModel):
    id: int
    person: PersonOut
    period_start: date
    period_end: date
    grade: str
    what: str
    how: str
    why: str
    composite_score: int | None
    updated_at: datetime | None


class ViperFeedbackUpsert(StrictModel):
    person: ViperPersonRef
    feedback_date: date
    note: str = Field(min_length=1)
    source: str | None = Field(default=None, max_length=40)
    grade_adjustment: int = Field(default=0, ge=-1, le=1)


class FeedbackOut(StrictModel):
    id: int
    person: PersonOut
    feedback_date: date
    note: str
    source: str | None
    grade_adjustment: int
    created_at: datetime


class ViperGoalUpsert(StrictModel):
    slug: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=240)
    owner_slug: str | None = None
    topic_id: str | None = None
    deadline: date | None = None
    status: GoalStatus = "active"
    progress_percent: int = Field(default=0, ge=0, le=100)
    last_update_at: datetime | None = None
    next_nudge_at: datetime | None = None
    progress_log: str | None = None


class GoalOut(StrictModel):
    id: int
    slug: str
    title: str
    owner: PersonOut | None
    topic_id: str | None
    deadline: date | None
    status: GoalStatus
    progress_percent: int
    last_update_at: datetime | None
    next_nudge_at: datetime | None
    latest_log: str | None


class ProjectTask(StrictModel):
    """A single checklist item for a project. `done` toggles completion."""

    text: str = Field(min_length=1, max_length=300)
    done: bool = False


class ProjectLogOut(StrictModel):
    id: int
    body: str
    created_at: datetime


class ViperProjectConditionUpsert(StrictModel):
    topic_id: str = Field(min_length=1, max_length=80)
    summary: str = Field(min_length=1)
    last_activity_at: datetime | None = None
    # The Viper agent writes plain task strings; they are stored as open (done=false).
    open_items: list[str] = Field(default_factory=list)


class ProjectCreate(StrictModel):
    """Admin: create a new project. `topic_id` is auto-generated when omitted."""

    title: str = Field(min_length=1, max_length=180)
    topic_id: str | None = Field(default=None, max_length=80)
    summary: str | None = None
    open_items: list[ProjectTask] = Field(default_factory=list)


class ProjectUpdate(StrictModel):
    """Admin: patch a project. Every field is optional; omitted fields are left unchanged."""

    title: str | None = Field(default=None, min_length=1, max_length=180)
    summary: str | None = None
    open_items: list[ProjectTask] | None = None
    active: bool | None = None


class ProjectLogCreate(StrictModel):
    body: str = Field(min_length=1, max_length=2000)


class ProjectDeleted(StrictModel):
    topic_id: str


class ProjectConditionOut(StrictModel):
    topic_id: str
    title: str | None
    summary: str | None
    last_activity_at: datetime | None
    open_items: list[ProjectTask]
    logs: list[ProjectLogOut] = Field(default_factory=list)
    active: bool = True
    updated_at: datetime | None


class DashboardOverview(StrictModel):
    today_attendance: list[AttendanceOut]
    weekly_summary: list[WeeklySummaryRow]
    missing_reports_count: int
    at_risk_goals: list[GoalOut]
    stale_project_topics: list[ProjectConditionOut]


class GoogleSheetTabPreview(StrictModel):
    title: str
    row_count: int
    column_count: int
    sample_range: str
    values: list[list[str]]


class GoogleSheetPreview(StrictModel):
    spreadsheet_id: str
    spreadsheet_title: str
    configured_name: str
    tabs: list[GoogleSheetTabPreview]


class GoogleSheetImportResult(StrictModel):
    spreadsheet_id: str
    spreadsheet_title: str
    imported: dict[str, int]
    skipped_tabs: list[str]
    notes: list[str]

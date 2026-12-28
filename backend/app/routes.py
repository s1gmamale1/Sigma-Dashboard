import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from . import ratelimit
from .attendance_sheet import import_attendance_sheet
from .auth import (
    RequestCredential,
    check_password,
    create_access_token,
    credential_password_unmoved,
    credential_unauthorized,
    get_current_user,
    hash_password,
    recheck_credential,
    request_credential,
    require_admin,
    require_edit,
    require_edit_or_viper,
    require_view,
    require_viper,
)
from .config import Settings, get_settings
from .db import get_db, utc_now
from .google_sheets import GoogleSheetError, get_sheet_preview, import_google_sheet_dashboard_data
from .permissions import permissions_for
# Safe at module scope: the delivery cleanup/concurrency modules import only models,
# db and schemas — never `routes` — so this does not close a cycle.
from .platform.delivery import cleanup as delivery_cleanup
from .platform.delivery.concurrency import (
    check_credential_expiry,
    is_write_contention,
    lock_project,
    lock_users,
    take_credential_lock,
)
from .platform.delivery.errors import DeliveryError
from .platform.sessions import claim_login, revoke_user_sessions
from .models import (
    Assignment,
    AuthSession,
    AttendanceRecord,
    AuditLog,
    Evaluation,
    Feedback,
    Goal,
    GoalLog,
    Person,
    ProjectCondition,
    ProjectLog,
    ProjectTopic,
    Report,
    User,
)
from .schemas import (
    AttendanceCell,
    AttendanceHistoryRow,
    AttendanceOut,
    ChangePasswordRequest,
    ChasePatchRequest,
    DashboardOverview,
    Envelope,
    GoalOut,
    GoogleSheetImportResult,
    GoogleSheetPreview,
    EvaluationOut,
    FeedbackOut,
    IdResult,
    LoginRequest,
    LoginResponse,
    MeOut,
    PerformanceRow,
    PersonOut,
    ProjectConditionOut,
    ProjectCreate,
    ProjectDeleted,
    ProjectLogCreate,
    ProjectLogOut,
    ProjectUpdate,
    ReportOut,
    ResetPasswordRequest,
    SheetSyncResult,
    UserCreate,
    UserDeleted,
    UserOut,
    UserUpdate,
    ViperAttendanceUpsert,
    ViperEvaluationUpsert,
    ViperFeedbackUpsert,
    ViperGoalUpsert,
    ViperProjectConditionUpsert,
    ViperReportUpsert,
    WeeklySummaryRow,
)
from .services import (
    add_project_log,
    apply_goal_status,
    compute_performance_rows,
    create_feedback,
    create_project,
    date_span,
    delete_project,
    delete_project_log,
    get_project_logs,
    parse_project_tasks,
    sync_attendance_to_sheet,
    update_project,
    upsert_attendance,
    upsert_evaluation,
    upsert_goal,
    upsert_project_condition,
    upsert_report,
    week_bounds,
)

logger = logging.getLogger("sigma.routes")

router = APIRouter(prefix="/api/v1")


def _err(description: str) -> dict:
    """Document an error response as the standard envelope (data null, error populated)."""
    return {"model": Envelope, "description": description}


UNAUTHORIZED = {401: _err("Missing or invalid admin bearer token.")}
VIPER_UNAUTHORIZED = {401: _err("Missing or invalid `X-Viper-Token`.")}
TOO_MANY_ATTEMPTS = {
    429: _err("Too many failed attempts from this client; try again in a minute.")
}
NOT_FOUND = {404: _err("Resource not found.")}
INVALID_RANGE = {422: _err("Invalid query parameters (e.g. `to` before `from`).")}
SHEET_ERROR = {400: _err("Google Sheet could not be read or imported.")}


def ok(data: object, meta: dict | None = None) -> Envelope:
    return Envelope(data=data, meta=meta or {}, error=None)


def person_out(person: Person) -> PersonOut:
    return PersonOut.model_validate(person)


def attendance_out(record: AttendanceRecord) -> AttendanceOut:
    return AttendanceOut(
        id=record.id,
        person=person_out(record.person),
        shift_date=record.shift_date,
        check_in_at=record.check_in_at,
        check_out_at=record.check_out_at,
        status=record.status,  # type: ignore[arg-type]
        minutes_late=record.minutes_late,
        chase_state=record.chase_state,  # type: ignore[arg-type]
        notes=record.notes,
    )


def goal_out(db: Session, goal: Goal) -> GoalOut:
    owner = db.get(Person, goal.owner_person_id) if goal.owner_person_id else None
    latest_log = db.scalar(
        select(GoalLog.body).where(GoalLog.goal_id == goal.id).order_by(GoalLog.created_at.desc()).limit(1)
    )
    return GoalOut(
        id=goal.id,
        slug=goal.slug,
        title=goal.title,
        owner=person_out(owner) if owner else None,
        topic_id=goal.topic_id,
        deadline=goal.deadline,
        status=apply_goal_status(goal),  # type: ignore[arg-type]
        progress_percent=goal.progress_percent,
        last_update_at=goal.last_update_at,
        next_nudge_at=goal.next_nudge_at,
        latest_log=latest_log,
    )


def project_condition_out(
    topic: ProjectTopic,
    condition: ProjectCondition | None,
    logs: list[ProjectLog] | None = None,
) -> ProjectConditionOut:
    return ProjectConditionOut(
        topic_id=topic.topic_id,
        title=topic.title,
        summary=(condition.summary or None) if condition else None,
        last_activity_at=condition.last_activity_at if condition else None,
        open_items=parse_project_tasks(condition.open_items_json) if condition else [],
        logs=[ProjectLogOut(id=log.id, body=log.body, created_at=log.created_at) for log in (logs or [])],
        active=topic.active,
        updated_at=condition.updated_at if condition else None,
    )


def build_project_out(db: Session, topic: ProjectTopic) -> ProjectConditionOut:
    """Assemble the full project payload (condition + recent logs) for a single topic."""
    condition = db.scalar(select(ProjectCondition).where(ProjectCondition.topic_id == topic.topic_id))
    return project_condition_out(topic, condition, get_project_logs(db, topic.topic_id))


@router.post(
    "/auth/login",
    response_model=Envelope[LoginResponse],
    tags=["Auth"],
    summary="Log in as admin",
    responses={**UNAUTHORIZED},
)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Envelope:
    """Exchange a username + password for a bearer JWT.

    Returns `data.access_token` (send it as `Authorization: Bearer <token>`), the
    account's `role`, and `must_change_password` (true when the password is a temp
    one that must be rotated before the rest of the API will respond).
    """
    client_key = request.client.host if request.client else "unknown"
    # Reserve the slot *before* bcrypt, so concurrent attempts share one budget. A
    # reservation only holds other attempts back until this one settles; only a settled
    # failure spends budget, so concurrent valid logins never lock an account out.
    rate_token = ratelimit.reserve(client_key)
    if rate_token is None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts — try again in a minute",
        )
    try:
        user = db.scalar(select(User).where(User.username == payload.username))
        # Snapshot the hash bcrypt is about to verify; claim_login re-asserts it is still live.
        expected_hash = user.password_hash if user else ""
        if user is None or not user.active or not check_password(payload.password, expected_hash):
            ratelimit.fail(client_key, rate_token)  # this attempt *is* a failed login
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
        # Refuse a login whose password was changed, reset or disabled while bcrypt ran.
        try:
            claim_login(db, user, expected_hash)
        except HTTPException:
            ratelimit.fail(client_key, rate_token)  # lost that race: also a failed login
            raise
        # Read the response fields while the instance is still loaded: the commit below
        # expires every attribute on it.
        username, display_name, role = user.username, user.display_name, user.role
        must_change_password = user.must_change_password
        db.commit()
    finally:
        # Settling is idempotent per token, so this is the refund on the happy path and a
        # no-op after either `fail()` above. Its real job is the unexpected exception: a
        # reservation that never settles would park every later login in reserve()'s wait.
        ratelimit.release(client_key, rate_token)
    token, expires_at = create_access_token(settings, username, role, password_hash=expected_hash)
    return ok(
        LoginResponse(
            access_token=token,
            expires_at=expires_at,
            username=username,
            display_name=display_name,
            role=role,  # type: ignore[arg-type]
            must_change_password=must_change_password,
        )
    )


@router.get(
    "/dashboard/overview",
    response_model=Envelope[DashboardOverview],
    tags=["Dashboard"],
    summary="Dashboard overview",
    responses={**UNAUTHORIZED},
)
def dashboard_overview(
    shift_date: date | None = Query(default=None, description="Shift day (YYYY-MM-DD); defaults to today."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """Aggregated home view for a shift day: tonight's attendance, the weekly lateness
    summary, the count of missing reports, at-risk goals, and stale project topics."""
    current = shift_date or date.today()
    week_start, week_end = week_bounds(current)
    today = get_today_attendance(current, db, _).data
    weekly = get_weekly_summary(week_start, db, _).data
    missing_reports_count = db.scalar(
        select(func.count(Report.id)).where(Report.report_date == current, Report.missing.is_(True))
    ) or 0
    goals = list(db.scalars(select(Goal).order_by(Goal.deadline.asc().nullslast()).limit(8)))
    at_risk_goals = [goal_out(db, goal) for goal in goals if apply_goal_status(goal) in {"active", "overdue"}]
    conditions = get_project_conditions(db, _).data
    stale = [
        item
        for item in conditions
        if item.updated_at is None or item.updated_at.date() < current - timedelta(days=2)
    ]
    return ok(
        DashboardOverview(
            today_attendance=today,
            weekly_summary=weekly,
            missing_reports_count=missing_reports_count,
            at_risk_goals=at_risk_goals,
            stale_project_topics=stale,
        )
    )


@router.get(
    "/attendance/today",
    response_model=Envelope[list[AttendanceOut]],
    tags=["Attendance"],
    summary="Tonight's attendance",
    responses={**UNAUTHORIZED},
)
def get_today_attendance(
    shift_date: date | None = Query(default=None, description="Shift day (YYYY-MM-DD); defaults to today."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """The attendance record for each person on the given shift day, ordered by roster."""
    current = shift_date or date.today()
    records = list(
        db.scalars(
            select(AttendanceRecord)
            .where(AttendanceRecord.shift_date == current)
            .join(Person)
            .order_by(Person.sort_order, Person.display_name)
        )
    )
    return ok([attendance_out(record) for record in records])


@router.get(
    "/attendance/history",
    response_model=Envelope[list[AttendanceHistoryRow]],
    tags=["Attendance"],
    summary="Attendance history grid",
    responses={**UNAUTHORIZED, **INVALID_RANGE},
)
def get_attendance_history(
    start: date = Query(alias="from", description="Inclusive start day (YYYY-MM-DD)."),
    end: date = Query(alias="to", description="Inclusive end day (YYYY-MM-DD)."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """A rows=people × cols=days grid over `[from, to]`. Days with no record return a
    `missing` cell, so every person has a full, gap-free row."""
    if end < start:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="to must be after from")
    people = list(db.scalars(select(Person).where(Person.active.is_(True)).order_by(Person.sort_order)))
    records = list(
        db.scalars(
            select(AttendanceRecord).where(
                AttendanceRecord.shift_date >= start,
                AttendanceRecord.shift_date <= end,
            )
        )
    )
    by_key = {(record.person_id, record.shift_date): record for record in records}
    rows = []
    for person in people:
        cells = []
        for day in date_span(start, end):
            record = by_key.get((person.id, day))
            cells.append(
                AttendanceCell(
                    date=day,
                    status=record.status if record else "missing",  # type: ignore[arg-type]
                    check_in_at=record.check_in_at if record else None,
                    check_out_at=record.check_out_at if record else None,
                )
            )
        rows.append(AttendanceHistoryRow(person=person_out(person), cells=cells))
    return ok(rows)


@router.get(
    "/attendance/weekly-summary",
    response_model=Envelope[list[WeeklySummaryRow]],
    tags=["Attendance"],
    summary="Weekly attendance summary",
    responses={**UNAUTHORIZED},
)
def get_weekly_summary(
    week_start: date = Query(description="Monday of the target week (YYYY-MM-DD)."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """Per-person counts of each attendance status (on_time / late / late_15 / no_show /
    absent) for the Mon–Sun week beginning at `week_start`. `meta` echoes the resolved
    `week_start`/`week_end`."""
    week_end = week_start + timedelta(days=6)
    people = list(db.scalars(select(Person).where(Person.active.is_(True)).order_by(Person.sort_order)))
    rows: list[WeeklySummaryRow] = []
    for person in people:
        records = list(
            db.scalars(
                select(AttendanceRecord).where(
                    AttendanceRecord.person_id == person.id,
                    AttendanceRecord.shift_date >= week_start,
                    AttendanceRecord.shift_date <= week_end,
                )
            )
        )
        counts = {status: 0 for status in ("on_time", "late", "late_15", "no_show", "absent")}
        for record in records:
            if record.status in counts:
                counts[record.status] += 1
        rows.append(
            WeeklySummaryRow(
                person=person_out(person),
                on_time=counts["on_time"],
                late=counts["late"],
                late_15=counts["late_15"],
                no_show=counts["no_show"],
                absent=counts["absent"],
            )
        )
    return ok(rows, meta={"week_start": week_start.isoformat(), "week_end": week_end.isoformat()})


@router.patch(
    "/attendance/{record_id}/chase-state",
    response_model=Envelope[AttendanceOut],
    tags=["Attendance"],
    summary="Update chase state",
    responses={**UNAUTHORIZED, **NOT_FOUND},
)
def patch_chase_state(
    record_id: int,
    payload: ChasePatchRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_edit),
) -> Envelope:
    """Set the chase state (`none` / `needs_chase` / `chased` / `resolved`) on one
    attendance record and return the updated record."""
    record = db.get(AttendanceRecord, record_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attendance record not found")
    record.chase_state = payload.chase_state
    db.commit()
    db.refresh(record)
    return ok(attendance_out(record))


@router.get(
    "/reports/daily",
    response_model=Envelope[list[ReportOut]],
    tags=["Reports"],
    summary="Daily reports",
    responses={**UNAUTHORIZED},
)
def get_daily_reports(
    report_date: date = Query(alias="date", description="Report day (YYYY-MM-DD)."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """Each person's report for the given day — summary, extras, rating (0–100), missing
    flag, source topic, and their active assignments."""
    reports = list(
        db.scalars(
            select(Report).where(Report.report_date == report_date).join(Person).order_by(Person.sort_order)
        )
    )
    result = []
    for report in reports:
        assignments = list(
            db.scalars(
                select(Assignment.assignment).where(
                    Assignment.person_id == report.person_id,
                    Assignment.active.is_(True),
                )
            )
        )
        result.append(
            ReportOut(
                id=report.id,
                person=person_out(report.person),
                report_date=report.report_date,
                summary=report.summary,
                extras=report.extras,
                rating=report.rating,
                missing=report.missing,
                source_topic=report.source_topic,
                assignments=assignments,
            )
        )
    latest = db.scalar(
        select(func.max(Report.report_date)).where(Report.report_date <= report_date)
    )
    return ok(result, {"latest_report_date": latest.isoformat() if latest else None})


def evaluation_out(evaluation: Evaluation, person: Person) -> EvaluationOut:
    return EvaluationOut(
        id=evaluation.id,
        person=person_out(person),
        period_start=evaluation.period_start,
        period_end=evaluation.period_end,
        grade=evaluation.grade,
        what=evaluation.what,
        how=evaluation.how,
        why=evaluation.why,
        composite_score=evaluation.composite_score,
        updated_at=evaluation.updated_at,
    )


def feedback_out(item: Feedback, person: Person) -> FeedbackOut:
    return FeedbackOut(
        id=item.id,
        person=person_out(person),
        feedback_date=item.feedback_date,
        note=item.note,
        source=item.source,
        grade_adjustment=item.grade_adjustment,
        created_at=item.created_at,
    )


@router.get(
    "/performance",
    response_model=Envelope[list[PerformanceRow]],
    tags=["Performance"],
    summary="Performance leaderboard",
    responses={**UNAUTHORIZED},
)
def get_performance(
    start: date = Query(alias="from", description="Inclusive start day (YYYY-MM-DD)."),
    end: date = Query(alias="to", description="Inclusive end day (YYYY-MM-DD)."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """Per-person performance over `[from, to]`, best→worst: WHAT (avg rating + trend, completion %,
    accomplishment) + HOW (avg check-in/out, status counts, compensation, avg hours, punctuality) +
    the output-anchored **composite grade** (attendance penalises; latest feedback adjusts ±1 band).
    Completion % is over Mon–Sat work-days."""
    rows = [PerformanceRow(person=person_out(person), **metrics) for person, metrics in compute_performance_rows(db, start, end)]
    return ok(rows)


@router.post(
    "/viper/evaluation",
    response_model=Envelope[EvaluationOut],
    tags=["Viper ingest"],
    summary="Upsert weekly evaluation (Viper)",
    responses={**VIPER_UNAUTHORIZED},
)
def viper_evaluation(
    payload: ViperEvaluationUpsert,
    db: Session = Depends(get_db),
    _: str = Depends(require_viper),
) -> Envelope:
    """Idempotent upsert of a person's holistic WHAT/HOW/WHY evaluation for a period (keyed on
    person + period_start + period_end). Produced weekly by Viper's performance-evaluation skill."""
    evaluation = upsert_evaluation(db, payload)
    db.commit()
    person = db.get(Person, evaluation.person_id)
    return ok(evaluation_out(evaluation, person))  # type: ignore[arg-type]


@router.get(
    "/evaluations",
    response_model=Envelope[list[EvaluationOut]],
    tags=["Performance"],
    summary="Evaluations in a window",
    responses={**UNAUTHORIZED},
)
def get_evaluations(
    start: date = Query(alias="from", description="Inclusive start day (YYYY-MM-DD)."),
    end: date = Query(alias="to", description="Inclusive end day (YYYY-MM-DD)."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """Evaluations whose period overlaps `[from, to]`, newest period first (latest per person is the
    one the Performance tab shows under WHY)."""
    evaluations = list(
        db.scalars(
            select(Evaluation)
            .where(Evaluation.period_start <= end, Evaluation.period_end >= start)
            .order_by(Evaluation.period_start.desc(), Evaluation.id.desc())
        )
    )
    result = [evaluation_out(ev, db.get(Person, ev.person_id)) for ev in evaluations]  # type: ignore[arg-type]
    return ok(result)


@router.post(
    "/viper/feedback",
    response_model=Envelope[FeedbackOut],
    tags=["Viper ingest"],
    summary="Add feedback note (Viper)",
    responses={**VIPER_UNAUTHORIZED},
)
def viper_feedback(
    payload: ViperFeedbackUpsert,
    db: Session = Depends(get_db),
    _: str = Depends(require_viper),
) -> Envelope:
    """Append a feedback note for a person (Abdul's judgment, logged as spoken). `grade_adjustment`
    (-1/0/+1) lets the most recent feedback in a window nudge the composite grade by a band."""
    item = create_feedback(db, payload)
    db.commit()
    person = db.get(Person, item.person_id)
    return ok(feedback_out(item, person))  # type: ignore[arg-type]


@router.get(
    "/feedback",
    response_model=Envelope[list[FeedbackOut]],
    tags=["Performance"],
    summary="Feedback in a window",
    responses={**UNAUTHORIZED},
)
def get_feedback(
    start: date = Query(alias="from", description="Inclusive start day (YYYY-MM-DD)."),
    end: date = Query(alias="to", description="Inclusive end day (YYYY-MM-DD)."),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """Feedback notes dated within `[from, to]`, newest first — the per-person timeline under WHY."""
    items = list(
        db.scalars(
            select(Feedback)
            .where(Feedback.feedback_date >= start, Feedback.feedback_date <= end)
            .order_by(Feedback.feedback_date.desc(), Feedback.id.desc())
        )
    )
    result = [feedback_out(item, db.get(Person, item.person_id)) for item in items]  # type: ignore[arg-type]
    return ok(result)


@router.get(
    "/goals",
    response_model=Envelope[list[GoalOut]],
    tags=["Goals"],
    summary="List goals",
    responses={**UNAUTHORIZED},
)
def get_goals(
    goal_status: str | None = Query(
        default=None, alias="status", description="Optional filter: active | overdue | done | paused."
    ),
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
) -> Envelope:
    """All goals (status derived from deadline), each with owner, progress, deadline,
    next nudge, and the latest progress-log entry. Optionally filter by `status`."""
    goals = list(db.scalars(select(Goal).order_by(Goal.deadline.asc().nullslast(), Goal.updated_at.desc())))
    result = [goal_out(db, goal) for goal in goals]
    if goal_status:
        result = [goal for goal in result if goal.status == goal_status]
    return ok(result)


@router.get(
    "/project-conditions",
    response_model=Envelope[list[ProjectConditionOut]],
    tags=["Projects"],
    summary="Project conditions",
    responses={**UNAUTHORIZED},
)
def get_project_conditions(
    db: Session = Depends(get_db),
    _: User = Depends(require_view),
    include_archived: bool = Query(default=False, description="Include archived (active=false) projects."),
) -> Envelope:
    """Condition for each project topic — rolling summary, last activity, the open task
    checklist, and the recent log timeline. Active projects only by default; pass
    `include_archived=true` to also return archived ones (so they can be restored)."""
    stmt = select(ProjectTopic).order_by(ProjectTopic.topic_id)
    if not include_archived:
        stmt = stmt.where(ProjectTopic.active.is_(True))
    return ok([build_project_out(db, topic) for topic in db.scalars(stmt)])


@router.post(
    "/projects",
    response_model=Envelope[ProjectConditionOut],
    tags=["Projects"],
    summary="Create a project",
    responses={**UNAUTHORIZED, 409: _err("A project with that topic_id already exists.")},
)
def create_project_endpoint(
    payload: ProjectCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_edit),
) -> Envelope:
    """Create a new project topic and its condition. `topic_id` is auto-generated when omitted."""
    try:
        topic = create_project(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    db.commit()
    return ok(build_project_out(db, topic))


@router.patch(
    "/projects/{topic_id}",
    response_model=Envelope[ProjectConditionOut],
    tags=["Projects"],
    summary="Update a project",
    responses={**UNAUTHORIZED, **NOT_FOUND},
)
def update_project_endpoint(
    topic_id: str,
    payload: ProjectUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_edit),
) -> Envelope:
    """Patch a project's title, summary, task checklist, or active (archive) flag. Omitted
    fields are left unchanged; archive sets `active=false` (hides it from the board)."""
    topic = update_project(db, topic_id, payload)
    if topic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="project not found")
    db.commit()
    return ok(build_project_out(db, topic))


@router.delete(
    "/projects/{topic_id}",
    response_model=Envelope[ProjectDeleted],
    tags=["Projects"],
    summary="Delete a project",
    responses={**UNAUTHORIZED, **NOT_FOUND},
)
def delete_project_endpoint(
    topic_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_edit),
) -> Envelope:
    """Permanently remove a project, its condition, and its logs. Referencing goals are detached."""
    if not delete_project(db, topic_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="project not found")
    db.commit()
    return ok(ProjectDeleted(topic_id=topic_id))


@router.post(
    "/projects/{topic_id}/logs",
    response_model=Envelope[ProjectConditionOut],
    tags=["Projects"],
    summary="Add a project log entry",
    responses={**UNAUTHORIZED, **NOT_FOUND},
)
def add_project_log_endpoint(
    topic_id: str,
    payload: ProjectLogCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_edit),
) -> Envelope:
    """Append a timestamped log entry and bump the project's last activity. Returns the full project."""
    log = add_project_log(db, topic_id, payload.body)
    if log is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="project not found")
    db.commit()
    topic = db.get(ProjectTopic, topic_id)
    return ok(build_project_out(db, topic))  # type: ignore[arg-type]


@router.delete(
    "/projects/{topic_id}/logs/{log_id}",
    response_model=Envelope[ProjectConditionOut],
    tags=["Projects"],
    summary="Delete a project log entry",
    responses={**UNAUTHORIZED, **NOT_FOUND},
)
def delete_project_log_endpoint(
    topic_id: str,
    log_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_edit),
) -> Envelope:
    """Remove a single log entry from a project. Returns the full project."""
    if not delete_project_log(db, topic_id, log_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="log not found")
    db.commit()
    topic = db.get(ProjectTopic, topic_id)
    return ok(build_project_out(db, topic))  # type: ignore[arg-type]


@router.post(
    "/viper/attendance",
    response_model=Envelope[AttendanceOut],
    tags=["Viper ingest"],
    summary="Upsert attendance (Viper)",
    responses={**VIPER_UNAUTHORIZED},
)
def viper_attendance(
    payload: ViperAttendanceUpsert,
    db: Session = Depends(get_db),
    _: str = Depends(require_viper),
) -> Envelope:
    """Idempotent upsert of one person's attendance for a shift day (keyed on person + date).
    The person must already be in the roster (422 otherwise). The status is derived server-side."""
    record = upsert_attendance(db, payload)
    db.commit()
    db.refresh(record)
    return ok(attendance_out(record))


@router.post(
    "/viper/report",
    response_model=Envelope[IdResult],
    tags=["Viper ingest"],
    summary="Upsert daily report (Viper)",
    responses={**VIPER_UNAUTHORIZED},
)
def viper_report(
    payload: ViperReportUpsert,
    db: Session = Depends(get_db),
    _: str = Depends(require_viper),
) -> Envelope:
    """Idempotent upsert of one person's daily report (keyed on person + date). Returns the report id."""
    report = upsert_report(db, payload)
    db.commit()
    db.refresh(report)
    return ok({"id": report.id})


@router.post(
    "/viper/goal",
    response_model=Envelope[GoalOut],
    tags=["Viper ingest"],
    summary="Upsert goal (Viper)",
    responses={**VIPER_UNAUTHORIZED},
)
def viper_goal(
    payload: ViperGoalUpsert,
    db: Session = Depends(get_db),
    _: str = Depends(require_viper),
) -> Envelope:
    """Idempotent upsert of a goal (keyed on `slug`). `progress_log`, if present, is appended
    as a timestamped log entry. Returns the resolved goal."""
    goal = upsert_goal(db, payload)
    db.commit()
    db.refresh(goal)
    return ok(goal_out(db, goal))


@router.post(
    "/viper/project-condition",
    response_model=Envelope[ProjectConditionOut],
    tags=["Viper ingest"],
    summary="Upsert project condition (Viper)",
    responses={**VIPER_UNAUTHORIZED},
)
def viper_project_condition(
    payload: ViperProjectConditionUpsert,
    db: Session = Depends(get_db),
    _: str = Depends(require_viper),
) -> Envelope:
    """Idempotent upsert of a topic's rolling condition (keyed on `topic_id`) — summary,
    last activity, and open items. Returns the resolved condition."""
    condition = upsert_project_condition(db, payload)
    db.commit()
    topic = db.get(ProjectTopic, condition.topic_id)
    return ok(project_condition_out(topic, condition))  # type: ignore[arg-type]


@router.post(
    "/sheets/sync/attendance",
    response_model=Envelope[SheetSyncResult],
    tags=["Google Sheets"],
    summary="Sync attendance to the sheet",
    responses={**UNAUTHORIZED},
)
def sheets_sync_attendance(db: Session = Depends(get_db), _: User = Depends(require_edit)) -> Envelope:
    """Push current attendance to the configured HR sheet and return the sync run's status."""
    run = sync_attendance_to_sheet(db)
    db.commit()
    return ok(
        {
            "id": run.id,
            "status": run.status,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "error_message": run.error_message,
        }
    )


@router.get(
    "/google-sheet/preview",
    response_model=Envelope[GoogleSheetPreview],
    tags=["Google Sheets"],
    summary="Preview the HR sheet",
    responses={**UNAUTHORIZED, **SHEET_ERROR},
)
def google_sheet_preview(
    sample_rows: int = Query(default=8, ge=1, le=25, description="Rows to sample per tab (1–25)."),
    settings: Settings = Depends(get_settings),
    _: User = Depends(require_view),
) -> Envelope:
    """Spreadsheet title and, per tab, its dimensions, sample range, and a few sample rows —
    used to verify the Google Sheet wiring before importing."""
    try:
        preview: GoogleSheetPreview = get_sheet_preview(settings, sample_rows=sample_rows)
    except GoogleSheetError as exc:
        logger.warning("google sheet operation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google Sheet operation failed — see server logs",
        ) from exc
    return ok(preview)


@router.post(
    "/google-sheet/import",
    response_model=Envelope[GoogleSheetImportResult],
    tags=["Google Sheets"],
    summary="Import recognized tabs",
    responses={**UNAUTHORIZED, **SHEET_ERROR},
)
def google_sheet_import(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _: User = Depends(require_edit),
) -> Envelope:
    """Import rows from tabs with recognizable canonical headers into the dashboard, returning
    counts of imported rows and any skipped tabs."""
    try:
        result: GoogleSheetImportResult = import_google_sheet_dashboard_data(settings, db)
    except GoogleSheetError as exc:
        logger.warning("google sheet operation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google Sheet operation failed — see server logs",
        ) from exc
    db.commit()
    return ok(result)


@router.post(
    "/attendance/import-sheet",
    response_model=Envelope[SheetSyncResult],
    tags=["Attendance"],
    summary="Import attendance from the HR sheet now",
    responses={
        401: _err("Missing or invalid credentials (edit-capable admin bearer token or `X-Viper-Token`)."),
        403: _err("Account is read-only (edit-capable JWT or `X-Viper-Token` required)."),
    },
)
def import_attendance_sheet_now(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _: str = Depends(require_edit_or_viper),
) -> Envelope:
    """Pull the wide `Sigma Attendnace` tab into the dashboard immediately — the same job the
    auto-sync loop runs on its interval. Accepts either an admin/manager JWT or the Viper
    ingest token (`X-Viper-Token`), so the ingest agent can refresh History right after it
    writes the sheet. Returns the recorded sync run (status + summary)."""
    run = import_attendance_sheet(settings, db)  # commits internally under the import lock
    return ok(
        SheetSyncResult(
            id=run.id,
            status=run.status,
            started_at=run.started_at,
            finished_at=run.finished_at,
            error_message=run.error_message,
        )
    )


# --------------------------------------------------------------------------- #
# Accounts: current-user info, self password change, and admin user management
# --------------------------------------------------------------------------- #

ADMIN_ONLY = {403: _err("Admin access required.")}


def user_out(user: User) -> UserOut:
    return UserOut.model_validate(user)


def me_out(user: User) -> MeOut:
    return MeOut(
        username=user.username,
        display_name=user.display_name,
        role=user.role,  # type: ignore[arg-type]
        permissions=permissions_for(user.role),
        must_change_password=user.must_change_password,
    )


def _hash_or_422(password: str) -> str:
    try:
        return hash_password(password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


def _deferred_hash(password: str) -> tuple[str | None, HTTPException | None]:
    """`_hash_or_422` with its refusal held back, so bcrypt can run before the lock.

    The hash must be computed *outside* the SQLite write lock — ~300 ms of bcrypt under
    it would serialize every other writer — but moving the call earlier would also move
    its 422 ahead of the duplicate-username 409 and the unknown-user 404, changing which
    error a caller sees first. Returning the exception instead of raising it keeps the
    work early and the refusal where it was: exactly one of the two values is `None`.
    """
    try:
        return _hash_or_422(password), None
    except HTTPException as exc:
        return None, exc


def _active_admin_count(db: Session) -> int:
    return db.scalar(
        select(func.count(User.id)).where(User.role == "admin", User.active.is_(True))
    ) or 0


def _lock_user_rows(db: Session, actor_id: int, *, target_id: int | None = None) -> None:
    """Position 1 of the lock order for the admin lane: ascending `id`, actor `FOR SHARE`.

    The acting admin's row is held `FOR SHARE`, never `FOR UPDATE`: the credential
    recheck below only needs that row's role, `active` flag and password revision to
    stay put for the duration, and `FOR SHARE` already blocks every write that could
    move one. `FOR UPDATE` on the *actor's* row is also the PostgreSQL deadlock the W5
    QA gate recorded: it is the one row mode that conflicts with the
    `FOR KEY SHARE` a concurrent delivery write takes on `users` through
    `delivery_projects.created_by_user_id`, so an admin write holding the actor row
    exclusively while waiting for the target row closed a cycle with a delivery write
    holding the target (its own actor, `FOR SHARE`) and waiting for the actor's row.
    `FOR SHARE` does not conflict with `FOR KEY SHARE`, so the delivery write's
    foreign-key lock is granted, it commits, and the cycle cannot form.

    `target_id` names the row this write *owns* and takes `FOR UPDATE` — a reset, an
    update or a delete of that account. When it is the actor's own row (a self reset or
    a self password change) the single exclusive lock is all that is taken; both rows
    otherwise go in ascending `id`, which is what §3.0.1 means by one lock order.
    """
    # Position 0 before position 1: on SQLite the engine write lock has to be held
    # before anything is read, and `lock_users`' own no-op write would otherwise be a
    # lock *upgrade* rather than a queue.
    _take_write_lock(db)
    actor_id = int(actor_id)
    if target_id is None:
        lock_users(db, [actor_id], mode="share")
        return
    target_id = int(target_id)
    if target_id == actor_id:
        lock_users(db, [actor_id], mode="update")
        return
    for user_id in sorted({actor_id, target_id}):
        lock_users(db, [user_id], mode="update" if user_id == target_id else "share")


#: Fixed signed bigint, shared by every transaction that can remove an account or an
#: active admin. Distinct from the scheduler's own advisory key; the two namespaces must
#: not collide.
_USER_REMOVAL_LOCK_KEY = 0x5349474D41555352


def _lock_user_removals(db: Session) -> None:
    """Serialize every removal of an account or of an active admin, before any row lock.

    Two different writes need this, for the same reason: each reads state no row lock of
    theirs covers, so two of them running at once each decide against a snapshot the
    other is about to invalidate. One key and one helper serialize them against each
    other as well as against themselves.

    **`delete_user`.** `cleanup_user_delivery_rows` touches membership rows the
    transaction never locked: it deletes the rows *naming* the account and then nulls
    `added_by_user_id` on the rows the account *added*. Two deletions with crossed
    ownership — each target's membership added by the other target — therefore each hold
    the row the other needs and close a cycle, on projects neither transaction has in
    common, so no amount of per-project or per-user ordering can prevent it. The old
    exclusive lock on the acting admin's row hid this for one admin only; two different
    admins never shared that row at all, and restoring an exclusive actor lock would
    reopen the earlier cycle with a concurrent delivery write.

    **`update_user`, when the payload could remove an admin.** The last-active-admin
    guard reads the aggregate `_active_admin_count`, which no row lock can hold still: a
    *self*-demotion or self-disable locks only the actor's own row, so two admins
    retiring themselves at the same moment hold disjoint rows, both count 2, and both
    commit — leaving zero active admins and nobody who can reach `PATCH /users/{id}` to
    undo it. Locking every admin row instead would be a growing lock set on an unbounded
    table and would still not cover the row a concurrent `delete_user` is removing.

    A transaction-scoped advisory lock covers all of it, because it is keyed on the
    *operation* rather than on any row: every such write, whoever runs it and whichever
    route it came in on, queues behind the one in flight and releases at commit or
    rollback — so the second one's `_active_admin_count` is read after the first
    committed and the existing 409/400 fires. It is also invisible to the foreign-key
    machinery — advisory locks live in their own namespace and conflict with nothing a
    delivery write takes — so the actor's row stays `FOR SHARE` and the
    `delete_user`-versus-delivery-write fix is untouched. The ascending-`id` user lock
    order, the last-admin and authority checks and the bounded retry all stay exactly as
    they were.

    SQLite needs nothing here: `_take_write_lock` already holds the single engine-wide
    write lock for the whole transaction, which serializes these writes outright.
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _USER_REMOVAL_LOCK_KEY})


def _take_write_lock(db: Session) -> None:
    """Position 0 on SQLite: hold the database write lock **before** anything is read.

    SQLite has no row locks — `with_for_update()` compiles away — so a `SELECT` that
    revalidates the acting account answers from a snapshot nothing is holding, and the r2
    review probed exactly that: two connections, a disable committed between the account
    check and the commit, and `change-password` answered **200 with `active=False` and
    the new password stored**. A row lock is not the fix here; the engine-wide write lock
    is, and it has to come first, because a lock taken *after* the read cannot make the
    read true again.

    The pattern is `jobs/queue.py:_lock_job_row`'s, for the same reason and with the same
    two branches: sqlite3's legacy transaction mode does not `BEGIN` for a `SELECT`, so a
    session that has only read is still outside a driver transaction and can be started
    with `BEGIN IMMEDIATE`; one that has already written is inside a deferred transaction,
    where `BEGIN` would error, so it is upgraded with a no-op `UPDATE ... WHERE 0` that
    changes no rows and safely retains a write lock already held.

    PostgreSQL is a no-op here and keeps its own modes: `lock_users` takes `FOR SHARE` on
    the actor and `FOR UPDATE` on the row a write owns (see `_lock_user_rows`), which is
    what removes the `delete_user` deadlock, and an engine-wide lock would throw that away.

    **No bcrypt may run while this is held.** A ~300 ms hash under the write lock would
    serialize every other writer behind it, so each caller computes its hashes first and
    takes the lock immediately before the revalidation.
    """
    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        return
    connection = db.connection()  # The pool checkout, where a wait can start.
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        # Upgrade a deferred transaction without discarding the caller's work.
        connection.exec_driver_sql("UPDATE users SET id = id WHERE 0")


def _revalidate_acting_account(db: Session, actor_id: int, *, require_admin_role: bool) -> User:
    """Re-read the acting account under the user lock and re-apply the dependency's gates.

    `require_admin`/`get_current_user` resolved the account before the route body ran, so
    a delete, a deactivation or a demotion landing inside the handler was invisible to
    every write except `delete_user`, which had this check inline — and r1 review probes
    confirmed `create_user`, `update_user`, `reset_user_password` and both
    change-password routes answered **200 and committed** for a demoted, disabled or
    deleted actor. The credential recheck cannot cover it: `recheck_credential`
    deliberately returns early for a missing account (the delivery lane answers that with
    its generic 404) and knows nothing about roles.

    The refusals are `delete_user`'s own, unchanged, so the whole lane answers one way: a
    deleted or deactivated actor is **401 `Account is disabled`** and a demoted one is
    **403 `Admin access required`**. Returns the live row, which is also what the audit
    actor name must come from — the caller's copy may be stale.
    """
    acting = db.get(User, int(actor_id), populate_existing=True)
    if acting is None or not acting.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account is disabled")
    if require_admin_role and acting.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return acting


def _recheck_acting_credential(
    db: Session,
    credential: RequestCredential,
    *,
    require_admin_role: bool,
    gate_password: bool = True,
) -> User:
    """Position 4 for the admin lane: the acting credential must still be live *here*.

    `require_admin` and `get_current_user` decide authentication once, before the route
    body runs, which is not enough for these writes: bcrypt costs ~300 ms per hash and
    `delete_user` walks every project the account belongs to, so a logout, a reset of
    the actor's own password, a session expiry or a bearer `exp` can all land inside the
    handler — and before this guard all four still committed, as the W5 QA gate found.

    This is the delivery lane's own recheck, reused: `recheck_credential` re-resolves
    the credential from live rows (session row unrevoked and unexpired, password
    revision unmoved, bearer `exp` still ahead) and `take_credential_lock` turns the
    read into a lock, so a concurrent logout must *wait* for this commit rather than
    race it. Refuses with `credential_unauthorized`, the identical 401 the dependency
    itself returns, and stores nothing because it runs before `commit()`.

    Two orderings are part of the contract. (1) It is called **before** any effect on
    the actor's own credential — a password self-change revokes its own sessions, so a
    lock taken afterwards would match 0 rows and the write would refuse its own effect.
    (2) `check_credential_expiry` is called **separately**, immediately before the
    commit, because a row lock protects against other writers and never against a clock.

    It also owns `_revalidate_acting_account`, so one call covers the whole of "may this
    actor still do this": the account, its `active` flag, its role for an admin write,
    and the credential itself. `require_admin_role` has **no default** so every write has
    to state it — the four `/users` writes pass `True`, `change-password` `False`.
    """
    # The SQLite write lock first, always: every read below — the account row, the
    # session row, the password revision — is only meaningful while nothing else can
    # change them, and `apply_password_change` reaches this point with no `lock_users`
    # call of its own. Already held by the four `/users` writes, where this is the
    # cheap `WHERE 0` upgrade.
    _take_write_lock(db)
    acting = _revalidate_acting_account(db, credential.user_id, require_admin_role=require_admin_role)
    recheck_credential(db, credential, gate_password=gate_password)
    take_credential_lock(db, credential)
    return acting


def _audit(db: Session, actor: str, action: str, resource: str, detail: dict | None = None) -> None:
    db.add(
        AuditLog(
            actor=actor,
            action=action,
            resource=resource,
            detail_json=json.dumps(detail or {}),
            created_at=utc_now(),
        )
    )


@router.get(
    "/auth/me",
    response_model=Envelope[MeOut],
    tags=["Auth"],
    summary="Current signed-in user",
    responses={**UNAUTHORIZED},
)
def auth_me(user: User = Depends(get_current_user)) -> Envelope:
    """The signed-in account plus its role permission map. Reachable even when a
    temp-password change is pending, so the frontend can show the change-password screen."""
    return ok(me_out(user))


@contextmanager
def password_change_budget(request: Request) -> Iterator[None]:
    """Hold one slot of `request`'s per-client login budget around a password change.

    Shared by **both** change-password routes — `POST /api/v1/auth/change-password`
    (legacy bearer or cookie) and `POST /api/v1/platform/auth/change-password` (cookie
    + CSRF) — exactly as `apply_password_change` is, and for the same reason: two
    copies of this admission policy drift, and the W5 cleanup gate found that they
    already had. The legacy route reserved nothing at all, so the budget the platform
    route spends could be worked around by sending the very same session's cookie to
    the legacy path, and the 401 refund below could never reach it.

    The policy, in the order it has to happen:

    * **Reserve before the work.** `reserve()` claims the slot ahead of
      `apply_password_change`, so concurrent attempts share one budget instead of all
      reaching bcrypt while the first one is still inside it.
    * **429 when refused.** `None` means confirmed failures alone fill the window, and
      the caller must be turned away without verifying anything.
    * **Charge a 400 and nothing else.** A wrong current password is the only outcome
      that a guesser can produce, so it is the only one that spends budget. Every `401`
      `apply_password_change` can raise is a *recheck* refusal — the session was
      revoked or expired, the account was retired, the stored password moved between
      authentication and the row read, or the compare-and-swap lost to an admin reset.
      None of those is reachable by trying passwords, because the auth dependency has
      already accepted the credential before `reserve()` runs; charging them let a
      concurrent reset or logout storm spend a shared per-IP login budget on somebody
      who typed nothing wrong, locking every account behind one NAT or proxy address
      out of signing in.
    * **Release in `finally`.** Settling is idempotent per token, so this is the refund
      on success and a no-op after `fail()`. Its real job is the unexpected exception:
      a reservation that never settles parks every later attempt in `reserve()`'s wait.
    """
    client_key = request.client.host if request.client else "unknown"
    rate_token = ratelimit.reserve(client_key)
    if rate_token is None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts — try again in a minute",
        )
    try:
        try:
            yield
        except HTTPException as exc:
            if exc.status_code == status.HTTP_400_BAD_REQUEST:
                ratelimit.fail(client_key, rate_token)  # a wrong current password
            raise
    finally:
        ratelimit.release(client_key, rate_token)


@router.post(
    "/auth/change-password",
    response_model=Envelope[MeOut],
    tags=["Auth"],
    summary="Change your own password",
    responses={
        **UNAUTHORIZED,
        400: _err("Current password is incorrect."),
        **TOO_MANY_ATTEMPTS,
    },
)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Envelope:
    """Set a new password, clear the temp-password flag, and require a fresh login.

    Failed attempts spend the same per-client budget as failed logins, through the same
    `password_change_budget` helper the platform route uses, so this route cannot be
    used to grind a current password and cannot be used to work around the other
    route's limit. A success costs nothing.
    """
    with password_change_budget(request):
        changed = apply_password_change(
            db, user, payload, credential=request_credential(request)
        )
    return ok(me_out(changed))


def apply_password_change(
    db: Session,
    user: User,
    payload: ChangePasswordRequest,
    *,
    credential: RequestCredential,
) -> User:
    """Verify the current password, write the new one, and revoke every session.

    Shared by `POST /api/v1/auth/change-password` (legacy bearer) and
    `POST /api/v1/platform/auth/change-password` (cookie + CSRF) so the two can never
    drift. Returns the refreshed `User`; raises 400 on a wrong current password, 422 on a
    new password bcrypt cannot take, and 401 when the row moved under us.

    `credential` is keyword-only and has **no default** so both routes have to state
    which credential they authenticated with; it is rechecked under the row lock below,
    before the password write, and its expiry re-read before the commit.
    """
    # Serialize with resets/deletes before checking the password. Auth may already
    # have loaded this identity, so refresh it after acquiring the row lock.
    user = db.scalar(
        select(User).where(User.id == user.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    # The hash bcrypt is about to verify. `FOR UPDATE` holds the row on PostgreSQL but is a
    # plain SELECT on SQLite, so the ~300ms bcrypt check below is a window in which an admin
    # reset can land; the conditional UPDATE re-asserts this exact hash at write time.
    previous_hash = user.password_hash
    # The row may have moved between the dependency accepting this credential and this
    # read: a double-submitted form, a concurrent self-change or an admin reset commits
    # a new hash, and on PostgreSQL the `FOR UPDATE` above guarantees the loser reads
    # that new hash. The password it typed was correct when it authenticated, so the
    # compare below would answer 400 and spend a slot of the shared per-IP login budget
    # on a client that typed nothing wrong — five double-submits from one address locked
    # that address out of signing in. This is the same question `recheck_credential`
    # asks, asked here because it has to be decided *before* bcrypt rather than after
    # it, and answered with the recheck's own 401, which the platform route refunds.
    # No lock is taken and no bcrypt runs: a digest compare against the hash in hand.
    if not credential_password_unmoved(credential, previous_hash):
        raise credential_unauthorized(credential)
    if not check_password(payload.current_password, previous_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
    new_hash = _hash_or_422(payload.new_password)
    # After the two bcrypt calls — the window this closes is exactly their ~600 ms — and
    # before the write, because the write revokes this credential's own session.
    # `gate_password=False`: this is the one route that is reachable *because*
    # `must_change_password` is set, so rechecking must not refuse it for being set.
    _recheck_acting_credential(
        db, credential, require_admin_role=False, gate_password=False
    )
    # Compare-and-swap, not a blind ORM write: a reset that committed while bcrypt ran has
    # already changed `password_hash`, so this matches 0 rows and the self-change loses the
    # race (401) instead of silently reinstating the password the admin just retired. The
    # Core UPDATE also reaches the server before `revoke_user_sessions` regardless of
    # autoflush (off in production, see db.py), keeping the users -> auth_sessions lock
    # order that `claim_login`, `reset_user_password` and `delete_user` all take.
    result = db.execute(
        update(User)
        .where(User.id == user.id, User.password_hash == previous_hash)
        .values(password_hash=new_hash, must_change_password=False)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    # Same transaction as the password write: a changed password must not leave any
    # session issued against the old one usable (this one included — sign in again).
    revoked = revoke_user_sessions(db, user.id)
    _audit(db, user.username, "change_password", f"user:{user.username}", {"sessions_revoked": revoked})
    check_credential_expiry(db, credential)
    db.commit()
    db.refresh(user)
    return user


@router.get(
    "/users",
    response_model=Envelope[list[UserOut]],
    tags=["Users"],
    summary="List users",
    responses={**UNAUTHORIZED, **ADMIN_ONLY},
)
def list_users(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> Envelope:
    """All login accounts, ordered by username. Admin only."""
    users = list(db.scalars(select(User).order_by(User.username)))
    return ok([user_out(u) for u in users])


@router.post(
    "/users",
    response_model=Envelope[UserOut],
    tags=["Users"],
    summary="Create a user",
    responses={**UNAUTHORIZED, **ADMIN_ONLY, 409: _err("Username already exists.")},
)
def create_user(
    payload: UserCreate,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> Envelope:
    """Create a login account with a temp password (defaults to forcing a change on first login)."""
    credential = request_credential(request)
    # Read before the rollback below expires the ORM instance (see `delete_user`).
    # Only the id survives the rollback below; the name comes from the revalidated row.
    admin_id = admin.id
    # bcrypt **before** the SQLite write lock: a ~300 ms hash under it would serialize
    # every other writer. Its 422 is still raised below, after the duplicate check, so
    # the first error a caller sees is unchanged.
    new_hash, hash_error = _deferred_hash(payload.temp_password)
    # End the read transaction auth opened, then write immediately: on SQLite a read
    # first would make position 1 a lock *upgrade* (SQLITE_BUSY, not a queue).
    db.rollback()
    _lock_user_rows(db, admin_id)
    acting = _recheck_acting_credential(db, credential, require_admin_role=True)
    if db.scalar(select(User).where(User.username == payload.username)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A user with that username already exists")
    if hash_error is not None:
        raise hash_error
    user = User(
        username=payload.username,
        display_name=payload.display_name,
        role=payload.role,
        password_hash=new_hash,
        active=True,
        must_change_password=payload.must_change_password,
    )
    db.add(user)
    _audit(db, acting.username, "create_user", f"user:{payload.username}", {"role": payload.role})
    # Flush **before** the expiry check, not inside `commit()`. Production sessions run
    # with `autoflush=False` (see `db.py`), so without this the INSERT's first arrival at
    # the server was inside the commit — and an uncommitted insert of the same username
    # in another transaction makes that arrival *wait* on the unique index. The W5 QA
    # gate measured the whole wait landing after the last expiry read: a bearer `exp`
    # that passed, or a session that expired, while the request was parked still
    # committed the account. Flushing here puts the wait ahead of the clock read, which
    # is the only ordering that can refuse it.
    try:
        db.flush()
    except IntegrityError:
        # The blocking transaction committed its own row, so the username really is
        # taken. Before this flush the same collision surfaced out of `db.commit()` as
        # an unhandled 500; every other response this route can give is reached before
        # the flush and is unchanged. The duplicate check above already owns the
        # already-committed case, so this is the same refusal, one instant later.
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A user with that username already exists"
        ) from None
    check_credential_expiry(db, credential)
    db.commit()
    db.refresh(user)
    return ok(user_out(user))


@router.patch(
    "/users/{user_id}",
    response_model=Envelope[UserOut],
    tags=["Users"],
    summary="Update a user",
    responses={**UNAUTHORIZED, **ADMIN_ONLY, **NOT_FOUND, 409: _err("Would remove the last active admin.")},
)
def update_user(
    user_id: int,
    payload: UserUpdate,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> Envelope:
    """Change a user's display name, role, or active flag. Refuses to demote or disable
    the last active admin (so you can never lock everyone out)."""
    credential = request_credential(request)
    # Only the id survives the rollback below; the name comes from the revalidated row.
    admin_id = admin.id
    # Decided from the payload alone, so it can be known before anything is read — which
    # is what lets the advisory lock be taken ahead of every row lock. A rename or an
    # `active: true` cannot retire an admin and pays nothing.
    would_remove_admin = (payload.role is not None and payload.role != "admin") or payload.active is False
    db.rollback()
    if would_remove_admin:
        # Position 0 for this payload, ahead of the user rows: a *self*-demotion locks
        # only the actor's own row, so two of them hold disjoint rows and the
        # last-active-admin aggregate below is read against a snapshot the other
        # transaction is about to invalidate. Serialized against `delete_user` too, on
        # the same key. See `_lock_user_removals`.
        _lock_user_removals(db)
    _lock_user_rows(db, admin_id, target_id=user_id)
    # Ahead of the mutations below, not after them: `recheck_credential` re-reads the
    # account with `populate_existing=True`, which with autoflush off (db.py) would
    # overwrite unflushed attribute changes on an admin editing its own row.
    acting = _recheck_acting_credential(db, credential, require_admin_role=True)
    user = db.get(User, user_id, populate_existing=True)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    if user.role == "admin" and user.active and would_remove_admin and _active_admin_count(db) <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot demote or disable the last active admin",
        )
    if payload.display_name is not None:
        user.display_name = payload.display_name
    if payload.role is not None:
        user.role = payload.role
    if payload.active is not None:
        user.active = payload.active
    _audit(db, acting.username, "update_user", f"user:{user.username}", payload.model_dump(exclude_none=True))
    check_credential_expiry(db, credential)
    db.commit()
    db.refresh(user)
    return ok(user_out(user))


@router.post(
    "/users/{user_id}/reset-password",
    response_model=Envelope[UserOut],
    tags=["Users"],
    summary="Reset a user's password",
    responses={**UNAUTHORIZED, **ADMIN_ONLY, **NOT_FOUND},
)
def reset_user_password(
    user_id: int,
    payload: ResetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> Envelope:
    """Set a new temp password for a user (defaults to forcing a change on next login)."""
    credential = request_credential(request)
    # Only the id survives the rollback below; the name comes from the revalidated row.
    admin_id = admin.id
    # bcrypt before the write lock (see `create_user`); the 422 is deferred to after the
    # target lookup so the order a caller sees is unchanged.
    new_hash, hash_error = _deferred_hash(payload.temp_password)
    db.rollback()
    # Match self-change/delete lock order: users first, then auth_sessions. The target
    # row is the one this write owns, so it takes `FOR UPDATE`; the actor's row only has
    # to stay still, so it takes `FOR SHARE` (see `_lock_user_rows`). An admin resetting
    # its *own* password is one row and one exclusive lock.
    _lock_user_rows(db, admin_id, target_id=user_id)
    # Before the write, because an admin resetting its own password revokes its own
    # sessions and must not be refused by its own effect.
    acting = _recheck_acting_credential(db, credential, require_admin_role=True)
    user = db.get(User, user_id, populate_existing=True)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    if hash_error is not None:
        # Deferred from before the lock so bcrypt never runs while it is held, and
        # raised here so an unknown `user_id` is still the 404 it always was.
        raise hash_error
    user.password_hash = new_hash
    user.must_change_password = payload.must_change_password
    # Same lock ordering as change_password: UPDATE users must hit the server before
    # UPDATE auth_sessions, and autoflush is off in production (see db.py).
    db.flush()
    # An admin reset is also used to lock out a compromised account, so it must take
    # that user's live sessions down with the old password, in the same transaction.
    revoked = revoke_user_sessions(db, user.id)
    _audit(db, acting.username, "reset_password", f"user:{user.username}", {"sessions_revoked": revoked})
    check_credential_expiry(db, credential)
    db.commit()
    db.refresh(user)
    return ok(user_out(user))


@router.delete(
    "/users/{user_id}",
    response_model=Envelope[UserDeleted],
    tags=["Users"],
    summary="Delete a user",
    responses={**UNAUTHORIZED, **ADMIN_ONLY, **NOT_FOUND, 400: _err("Cannot delete yourself or the last admin.")},
)
def delete_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> Envelope:
    """Permanently delete a user. You cannot delete yourself or the last active admin —
    disable those instead (PATCH active=false).

    W4 adds one refusal path (§2.0): an account named by any delivery *history* column
    cannot be deleted, because who submitted or accepted what must not be erasable.
    The success contract and response shape are unchanged.
    """
    # Both are read **before the loop**: a rollback expires the ORM instance, and
    # re-reading `admin.username` on a later attempt raises `ObjectDeletedError` when
    # the actor was deleted in between — escaping as a 500 instead of the controlled
    # 401 the revalidation below is there to give. The audit row uses the *revalidated*
    # actor's username anyway; this value only has to survive the attempt loop.
    admin_id = admin.id
    admin_username = admin.username
    credential = request_credential(request)
    for attempt in range(1, _DELETE_USER_ATTEMPTS + 1):
        try:
            # Every attempt rechecks: a retry re-runs this body without re-running the
            # auth dependency, so a logout or expiry between attempts must be caught by
            # the attempt that commits, not by the one that already rolled back.
            return _delete_user_locked(db, admin_id, admin_username, user_id, credential)
        except delivery_cleanup.MembershipSetChanged:
            # A membership appeared on a project outside the locked set. A set
            # enumerated before the locks is only safe if a change is detected, so
            # this is a retry from the top, not a warning.
            db.rollback()
            if attempt == _DELETE_USER_ATTEMPTS:
                raise _delete_user_contention() from None
        except OperationalError as exc:
            # Lock contention is not a conflict with the request: SQLITE_BUSY and
            # PostgreSQL deadlock/serialization failures retry the whole transaction
            # under the same bounded policy as every delivery write (§3.6).
            db.rollback()
            if not is_write_contention(exc):
                raise
            if attempt == _DELETE_USER_ATTEMPTS:
                raise _delete_user_contention() from exc
        except (HTTPException, DeliveryError):
            db.rollback()
            raise
    raise AssertionError("unreachable")  # pragma: no cover


def _delete_user_contention() -> DeliveryError:
    return DeliveryError(
        503,
        "WRITE_CONFLICT_RETRY",
        "This account is busy with concurrent delivery writes; retry this request.",
        {"attempts": _DELETE_USER_ATTEMPTS},
        headers={"Retry-After": "1"},
    )


#: `delete_user` retries the whole transaction when the locked project set turns out
#: to be stale, exactly as the delivery write runner does (§3.6).
_DELETE_USER_ATTEMPTS = 3


def _delete_user_locked(
    db: Session,
    admin_id: int,
    admin_username: str,
    user_id: int,
    credential: RequestCredential,
) -> Envelope:
    """One attempt, acquiring in the shared lock order of §3.0.1.

    `users` (ascending id) → `delivery_projects` (ascending id) → child delivery rows
    → `auth_sessions`. The pre-W4 code took the `users` row first for exactly this
    reason — to mirror `change_password` — and W4 only extends the same discipline to
    the projects this account is a member of.

    **Nothing is read before the lock.** Every id this function needs is a parameter,
    captured by the caller before the rollback, so that the `users` lock really is the
    first statement of the transaction: on SQLite a read first would make the lock a
    *lock upgrade* (SQLITE_BUSY rather than a queue) and would leave an obsolete
    snapshot behind the membership enumeration below.

    The target row is taken **`FOR UPDATE`**, not `FOR SHARE`: unlike a delivery write,
    this path takes exclusive ownership of the row it is about to remove. The acting
    admin's row is taken `FOR SHARE` — see `_lock_user_rows` for why that one mode
    difference is what removes the PG17 deadlock with a concurrent delivery write by the
    account being deleted. Both rows go in ascending `id`.
    """
    # End the read transaction auth opened, then write *immediately*.
    db.rollback()
    # Position 0 for this path specifically, ahead of the user rows: `cleanup` reaches
    # membership rows no row lock here covers, so deletions are serialized against each
    # other as an operation. See `_lock_user_removals`.
    _lock_user_removals(db)
    _lock_user_rows(db, admin_id, target_id=user_id)
    # Enumerated under the lock. On SQLite the no-op write above already holds the
    # engine-wide write lock, so this cannot race; on PostgreSQL `FOR UPDATE` on the
    # user does not block a membership insert, which is what the re-check below is for.
    locked_projects = delivery_cleanup.membership_project_ids(db, user_id)
    for project_id in locked_projects:
        if not lock_project(db, project_id, missing_ok=True):
            raise delivery_cleanup.MembershipSetChanged()
    db.expire_all()

    # The *acting admin* is revalidated too, on every attempt (finding r2-2). The
    # `require_admin` dependency ran before the locks, and a retry re-runs this body
    # without re-running the dependency — so a demotion, a deactivation or a delete of
    # the actor between attempts would otherwise go unnoticed and the delete would
    # still commit. The refusals are the ones `require_admin` itself would give. It runs
    # here, ahead of the target checks, because authority decides before anything else
    # does; `_recheck_acting_credential` re-reads the same row under the same lock near
    # the commit, which cannot disagree and is what keeps every write on one helper.
    acting = _revalidate_acting_account(db, admin_id, require_admin_role=True)

    user = db.get(User, user_id, populate_existing=True)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    if user.id == admin_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot delete your own account")
    if user.role == "admin" and user.active and _active_admin_count(db) <= 1:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete the last active admin")

    if delivery_cleanup.membership_project_ids(db, user_id) != locked_projects:
        raise delivery_cleanup.MembershipSetChanged()

    history = delivery_cleanup.delivery_history_references(db, user_id)
    if history:
        raise DeliveryError(
            409,
            "USER_HAS_DELIVERY_HISTORY",
            "This account is referenced by delivery history. Disable it instead (PATCH active=false).",
            {"references": history},
        )
    orphaned = delivery_cleanup.projects_left_managerless(db, user_id)
    if orphaned:
        raise DeliveryError(
            409,
            "LAST_MANAGER",
            "Removing this account would leave a project without a manager.",
            {"project_ids": orphaned},
        )

    cleaned = delivery_cleanup.cleanup_user_delivery_rows(db, user_id)
    # Position 4, after the child delivery rows and before `auth_sessions` is touched at
    # all — `auth_sessions` is last in the one lock order (§3.0.1), so the acting
    # credential's own row is locked here and not up at position 1. This path never
    # deletes the actor (self-delete is refused above), so it cannot refuse its own
    # effect; the target's sessions go next.
    _recheck_acting_credential(db, credential, require_admin_role=True)
    # Sessions must not outlive their user: SQLite does not enforce the FK by default,
    # and a reused user id would otherwise let an old cookie resolve to a new account.
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.delete(user)
    # From the revalidated row, not the caller's possibly-stale copy.
    _audit(db, acting.username, "delete_user", f"user:{user.username}", cleaned)
    check_credential_expiry(db, credential)
    db.commit()
    return ok(UserDeleted(id=user_id))

"""Unconditional W3 core reads over existing DB models, guarded by platform areas.

Date windows end on *today in the configured business timezone* (`settings.timezone`,
Asia/Tashkent) and cover today and the previous days - 1 dates (never future dates).
A UTC "today" would cut the window at 05:00 local and drop a shift day's rows for the
first five hours of every local day. Person detail activity is all-time. Report is the
existing daily-report model. No seeds, mock rows, or feature flags are used here.
"""

from datetime import date, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import Settings, get_settings
from ..db import get_db, utc_now
from ..models import AttendanceRecord, AuthSession, Evaluation, Feedback, Person, Report, User
from ..permissions import areas_for_role, can_access_area, require_area
from ..routes import ok
from .ids import MAX_PLATFORM_ID, MIN_PLATFORM_ID, BoundedIdRoute
from ..schemas import Envelope, ensure_utc

router = APIRouter(prefix="/api/v1/platform", tags=["Platform reads"], route_class=BoundedIdRoute)

_PERSON_FIELDS = ("id", "slug", "display_name", "active", "sort_order", "created_at")
_USER_FIELDS = (
    "id", "username", "display_name", "role", "active", "must_change_password",
    "created_at", "last_login_at",
)
_EVALUATION_FIELDS = (
    "id", "person_id", "period_start", "period_end", "grade", "what", "how", "why",
    "composite_score", "created_at", "updated_at",
)
_FEEDBACK_FIELDS = (
    "id", "person_id", "feedback_date", "note", "source", "grade_adjustment", "created_at",
)


def _ok(payload):
    """`ok`, with every datetime in a handwritten payload carrying its UTC offset.

    These reads build plain dicts straight off the rows (`_fields`), so they have no
    response model to hang the rule on — `PlatformModel` covers the typed delivery
    surface, and this covers the rest. Plain dates pass through untouched.
    """
    return ok(ensure_utc(payload))


def business_today(settings: Settings) -> date:
    """Today's calendar date in the configured business timezone.

    An unknown `SIGMA_TIMEZONE` falls back to UTC rather than 500-ing a read: the window
    is then one shift-day wide in the wrong zone, which is still a usable dashboard.
    """
    try:
        tz = ZoneInfo(settings.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return utc_now().date()
    return utc_now().astimezone(tz).date()


def _fields(row, names: tuple[str, ...]) -> dict:
    """Explicit allowlists keep auth hashes and future internal columns off the wire."""
    return {name: getattr(row, name) for name in names}


def _count(db: Session, model, *conditions) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*conditions)) or 0


def _get_or_404(db: Session, model, row_id: int):
    row = db.get(model, row_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Not found")
    return row


def _performance_summary(person: Person, evaluation_count: int, latest_rating: int | None, feedback_count: int) -> dict:
    return {
        "person_id": person.id,
        "slug": person.slug,
        "display_name": person.display_name,
        "active": person.active,
        "evaluation_count": evaluation_count,
        "latest_rating": float(latest_rating) if latest_rating is not None else None,
        "feedback_count": feedback_count,
    }


@router.get("/home", response_model=Envelope)
def home(
    user: User = Depends(require_area("home")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Envelope:
    today = business_today(settings)
    followups = db.scalars(
        select(AttendanceRecord).where(AttendanceRecord.chase_state == "needs_chase")
        .order_by(AttendanceRecord.shift_date, AttendanceRecord.id)
    ).all()
    # Home showed `Person #3` and a raw record id. The names come from **one** added
    # query over the list's distinct person ids, never one per row — and they disclose
    # nothing new: every role with `home: read` also has `people: read`, so all three can
    # already read `display_name` and `slug` for every person from
    # `GET /api/v1/platform/people`, from the same `_PERSON_FIELDS` allowlist. No user,
    # session or password column is added here.
    people = {
        row[0]: row
        for row in db.execute(
            select(Person.id, Person.slug, Person.display_name).where(
                Person.id.in_(sorted({row.person_id for row in followups}))
            )
        ).all()
    }
    return _ok({
        "role": user.role,
        "areas": areas_for_role(user.role),
        "summary": {
            "active_people": _count(db, Person, Person.active.is_(True)),
            "pending_attendance_followups": len(followups),
            "recent_reports_7d": _count(
                db, Report, Report.report_date >= today - timedelta(days=6), Report.report_date <= today,
            ),
            "users_total": _count(db, User) if can_access_area(user.role, "administration") else None,
        },
        "needs_attention": [
            {"type": "attendance_followup", "attendance_id": row.id, "person_id": row.person_id,
             "person_slug": people[row.person_id][1] if row.person_id in people else None,
             "person_display_name": people[row.person_id][2] if row.person_id in people else None,
             "shift_date": row.shift_date, "chase_state": row.chase_state}
            for row in followups
        ],
    })


@router.get("/performance", response_model=Envelope)
def performance(
    # Bounded like every other platform filter (`GET /platform/reviews`): past the 32-bit
    # column range this is a driver cast failure and a 500, not a lookup miss. 422 rather
    # than the generic 404 because a query filter is not a path id — see `list_tasks`.
    person_id: int | None = Query(default=None, ge=MIN_PLATFORM_ID, le=MAX_PLATFORM_ID),
    days: int = Query(default=30, ge=1, le=365),
    _: User = Depends(require_area("performance")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Envelope:
    today = business_today(settings)
    since = today - timedelta(days=days - 1)
    people_query = select(Person).order_by(Person.sort_order, Person.id)
    if person_id is not None:
        people_query = people_query.where(Person.id == person_id)
    people = db.scalars(people_query).all()
    items = []
    if people:
        # Count and select the latest score in SQL, with a fixed number of queries
        # regardless of the number of people. Period end defines evaluation recency.
        person_ids = select(people_query.subquery().c.id)
        ranked = select(
            Evaluation.person_id, Evaluation.composite_score,
            func.count().over(partition_by=Evaluation.person_id).label("evaluation_count"),
            func.row_number().over(
                partition_by=Evaluation.person_id,
                order_by=(Evaluation.period_end.desc(), Evaluation.period_start.desc(), Evaluation.id.desc()),
            ).label("position"),
        ).where(
            Evaluation.person_id.in_(person_ids), Evaluation.period_end >= since, Evaluation.period_end <= today,
        ).subquery()
        evaluations = {
            row.person_id: row for row in db.execute(select(ranked).where(ranked.c.position == 1))
        }
        feedback_counts = dict(db.execute(
            select(Feedback.person_id, func.count()).where(
                Feedback.person_id.in_(person_ids), Feedback.feedback_date >= since, Feedback.feedback_date <= today,
            ).group_by(Feedback.person_id)
        ).all())
        for person in people:
            evaluation = evaluations.get(person.id)
            items.append(_performance_summary(
                person, evaluation.evaluation_count if evaluation else 0,
                evaluation.composite_score if evaluation else None, feedback_counts.get(person.id, 0),
            ))
    return _ok({"items": items, "totals": {
        "people_count": len(items),
        "evaluation_count": sum(item["evaluation_count"] for item in items),
        "feedback_count": sum(item["feedback_count"] for item in items),
    }})


@router.get("/performance/{person_id}", response_model=Envelope)
def person_performance(
    person_id: int, _: User = Depends(require_area("performance")), db: Session = Depends(get_db),
) -> Envelope:
    person = _get_or_404(db, Person, person_id)
    evaluations = db.scalars(
        select(Evaluation).where(Evaluation.person_id == person_id)
        .order_by(Evaluation.period_end.desc(), Evaluation.period_start.desc(), Evaluation.id.desc())
    ).all()
    feedback = db.scalars(
        select(Feedback).where(Feedback.person_id == person_id)
        .order_by(Feedback.feedback_date.desc(), Feedback.id.desc())
    ).all()
    return _ok({
        **_performance_summary(
            person, len(evaluations), evaluations[0].composite_score if evaluations else None, len(feedback),
        ),
        "evaluations": [_fields(row, _EVALUATION_FIELDS) for row in evaluations],
        "feedback": [_fields(row, _FEEDBACK_FIELDS) for row in feedback],
    })


@router.get("/people", response_model=Envelope)
def people(
    active_only: bool = False, _: User = Depends(require_area("people")), db: Session = Depends(get_db),
) -> Envelope:
    query = select(Person).order_by(Person.sort_order, Person.id)
    if active_only:
        query = query.where(Person.active.is_(True))
    items = [_fields(person, _PERSON_FIELDS) for person in db.scalars(query)]
    return _ok({"items": items, "total": len(items)})


@router.get("/people/{person_id}", response_model=Envelope)
def person_profile(
    person_id: int, _: User = Depends(require_area("people")), db: Session = Depends(get_db),
) -> Envelope:
    person = _get_or_404(db, Person, person_id)
    return _ok({
        **_fields(person, _PERSON_FIELDS),
        "activity_counts": {
            "evaluations": _count(db, Evaluation, Evaluation.person_id == person_id),
            "feedback": _count(db, Feedback, Feedback.person_id == person_id),
            "reports": _count(db, Report, Report.person_id == person_id),
            "attendance": _count(db, AttendanceRecord, AttendanceRecord.person_id == person_id),
        },
    })


@router.get("/administration/overview", response_model=Envelope)
def administration_overview(
    _: User = Depends(require_area("administration")), db: Session = Depends(get_db),
) -> Envelope:
    active_sessions = db.scalar(
        select(func.count()).select_from(AuthSession).join(User, User.id == AuthSession.user_id).where(
            AuthSession.revoked_at.is_(None), AuthSession.expires_at > utc_now(), User.active.is_(True),
        )
    ) or 0
    return _ok({
        "users_total": _count(db, User),
        "active_users": _count(db, User, User.active.is_(True)),
        "admins_count": _count(db, User, User.role == "admin"),
        "active_sessions_count": active_sessions,
        "role_area_map": {role: areas_for_role(role) for role in ("admin", "manager", "viewer")},
    })


@router.get("/administration/users", response_model=Envelope)
def administration_users(
    _: User = Depends(require_area("administration")), db: Session = Depends(get_db),
) -> Envelope:
    items = [_fields(user, _USER_FIELDS) for user in db.scalars(select(User).order_by(User.id))]
    return _ok({"items": items, "total": len(items)})


@router.get("/administration/users/{user_id}", response_model=Envelope)
def administration_user(
    user_id: int, _: User = Depends(require_area("administration")), db: Session = Depends(get_db),
) -> Envelope:
    return _ok(_fields(_get_or_404(db, User, user_id), _USER_FIELDS))

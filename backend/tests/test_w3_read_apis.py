"""W3 reads use real ORM rows, platform auth, generic 404s and exact envelopes."""

from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from backend.app.auth import require_view
from backend.app.db import utc_now
from backend.app.platform.read_routes import business_today
from backend.app.models import (
    AttendanceRecord,
    AuthSession,
    Evaluation,
    Feedback,
    Person,
    Report,
    User,
)
from backend.tests.conftest import assert_envelope, cookie_login, user_headers
from backend.tests.test_w3_permissions import expected_areas
from backend.tests.test_w3_permissions import w3_env as w3_env  # noqa: PLC0414 -- pytest fixture export

PREFIX = "/api/v1/platform"
PATHS = (
    "/home", "/performance", "/performance/1", "/people", "/people/1",
    "/administration/overview", "/administration/users", "/administration/users/1",
)
USER_FIELDS = {"id", "username", "display_name", "role", "active", "must_change_password", "created_at", "last_login_at"}
PERSON_FIELDS = {"id", "slug", "display_name", "active", "sort_order", "created_at"}


def get(client, path, headers, status=200, message=None):
    return assert_envelope(client.get(PREFIX + path, headers=headers), status, message=message)["data"]


@pytest.fixture
def seeded(w3_env):
    client, db, settings = w3_env
    # Home/Performance windows end on today in the business timezone, not UTC, so the
    # fixture rows must be dated the same way or "today" and "future" rows land in the
    # wrong window for the five UTC hours that are already tomorrow in Asia/Tashkent.
    today = business_today(settings)
    first = Person(slug="alpha", display_name="Alpha", sort_order=2)
    second = Person(slug="beta", display_name="Beta", sort_order=1, active=False)
    db.add_all([first, second])
    db.flush()
    db.add_all([
        Evaluation(person_id=first.id, period_start=today - timedelta(days=6), period_end=today,
                   grade="Good", composite_score=83, what="Delivered", how="Reviewed", why="Goal"),
        Evaluation(person_id=first.id, period_start=today - timedelta(days=40), period_end=today - timedelta(days=34),
                   grade="Fair", composite_score=65),
        Evaluation(person_id=second.id, period_start=today - timedelta(days=6), period_end=today,
                   grade="Good", composite_score=None),
        Feedback(person_id=first.id, feedback_date=today, note="Real feedback", source="review"),
        Feedback(person_id=first.id, feedback_date=today - timedelta(days=40), note="Old feedback"),
        Feedback(person_id=second.id, feedback_date=today, note="Other person"),
        Report(person_id=first.id, report_date=today, summary="Today's report"),
        Report(person_id=first.id, report_date=today - timedelta(days=6), summary="Six days ago"),
        Report(person_id=first.id, report_date=today - timedelta(days=7), summary="Outside seven days"),
        Report(person_id=first.id, report_date=today + timedelta(days=1), summary="Future"),
        AttendanceRecord(person_id=first.id, shift_date=today, status="no_show", chase_state="needs_chase"),
        AttendanceRecord(person_id=first.id, shift_date=today - timedelta(days=1), status="late", chase_state="chased"),
        AttendanceRecord(person_id=second.id, shift_date=today, status="absent", chase_state="resolved"),
    ])
    db.commit()
    return client, db, settings, first.id, second.id


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("credential", ("missing", "viper_header", "viper_bearer"))
def test_platform_reads_reject_machine_or_missing_credentials(w3_env, path, credential):
    client, _, settings = w3_env
    headers = {"viper_header": {"X-Viper-Token": settings.viper_token},
               "viper_bearer": {"Authorization": f"Bearer {settings.viper_token}"}, "missing": {}}[credential]
    get(client, path, headers, 401, "Invalid token" if credential == "viper_bearer" else "Missing bearer token")


@pytest.mark.parametrize("role", ("manager", "viewer"))
@pytest.mark.parametrize("auth", ("cookie", "bearer"))
@pytest.mark.parametrize("path", (*PATHS[-3:], "/administration/users/999999"))
def test_administration_is_hidden(w3_env, role, auth, path):
    client, _, settings = w3_env
    headers = user_headers(settings, role) if auth == "bearer" else {}
    if auth == "cookie":
        cookie_login(client, role)
    get(client, path, headers, 404, "Not found")


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("auth", ("cookie", "bearer"))
def test_password_change_gate_precedes_reads(w3_env, path, auth):
    client, db, settings = w3_env
    db.scalar(select(User).where(User.username == "admin")).must_change_password = True
    db.commit()
    headers = user_headers(settings, "admin") if auth == "bearer" else {}
    if auth == "cookie":
        cookie_login(client, "admin")
    get(client, path, headers, 403, "PASSWORD_CHANGE_REQUIRED: set a new password before continuing")


@pytest.mark.parametrize("auth", ("cookie", "bearer"))
def test_empty_business_database_all_endpoints(w3_env, auth):
    client, _, settings = w3_env
    headers = user_headers(settings, "admin") if auth == "bearer" else {}
    if auth == "cookie":
        cookie_login(client, "admin")
    home = get(client, "/home", headers)
    assert home == {"role": "admin", "areas": expected_areas("admin"), "summary": {
        "active_people": 0, "pending_attendance_followups": 0, "recent_reports_7d": 0, "users_total": 3,
    }, "needs_attention": []}
    assert get(client, "/performance", headers) == {"items": [], "totals": {
        "people_count": 0, "evaluation_count": 0, "feedback_count": 0,
    }}
    assert get(client, "/people", headers) == {"items": [], "total": 0}
    for path in ("/performance/999999", "/people/999999", "/administration/users/999999"):
        get(client, path, headers, 404, "Not found")
    overview = get(client, "/administration/overview", headers)
    assert overview == {"users_total": 3, "active_users": 3, "admins_count": 1,
                        "active_sessions_count": int(auth == "cookie"),
                        "role_area_map": {role: expected_areas(role) for role in ("admin", "manager", "viewer")}}
    users = get(client, "/administration/users", headers)
    assert users["total"] == len(users["items"]) == 3
    for user in users["items"]:
        assert set(user) == USER_FIELDS
        assert get(client, f'/administration/users/{user["id"]}', headers) == user


def test_truly_empty_database_counts(w3_env):
    client, db, _ = w3_env
    db.execute(delete(User))
    db.commit()
    # Only this zero-row case mocks identity; other tests exercise real cookie/JWT auth.
    client.app.dependency_overrides[require_view] = lambda: User(username="empty-test", role="admin")
    assert get(client, "/home", {})["summary"] == {
        "active_people": 0, "pending_attendance_followups": 0, "recent_reports_7d": 0, "users_total": 0,
    }
    assert get(client, "/performance", {})["items"] == []
    assert get(client, "/people", {}) == {"items": [], "total": 0}
    assert get(client, "/administration/users", {}) == {"items": [], "total": 0}
    overview = get(client, "/administration/overview", {})
    assert all(overview[key] == 0 for key in ("users_total", "active_users", "admins_count", "active_sessions_count"))
    for path in ("/people/1", "/performance/1", "/administration/users/1"):
        get(client, path, {}, 404, "Not found")


@pytest.mark.parametrize("role", ("admin", "manager", "viewer"))
@pytest.mark.parametrize("auth", ("cookie", "bearer"))
def test_seeded_people_performance_and_home(seeded, role, auth):
    client, db, settings, first_id, second_id = seeded
    headers = user_headers(settings, role) if auth == "bearer" else {}
    if auth == "cookie":
        cookie_login(client, role)
    home = get(client, "/home", headers)
    assert home["role"] == role
    assert home["areas"] == expected_areas(role)
    assert home["summary"] == {
        "active_people": 1,
        "pending_attendance_followups": 1,
        "recent_reports_7d": 2,
        "users_total": 3 if role == "admin" else None,
    }
    pending = db.scalar(select(AttendanceRecord).where(AttendanceRecord.chase_state == "needs_chase"))
    # W5 §5 adds `person_slug` and `person_display_name` to every followup item: Home
    # was showing `Person #3` and a raw record id. Both columns are already readable by
    # every role that can reach `/home` (see test_w5_read_models.py).
    assert home["needs_attention"] == [{"type": "attendance_followup", "attendance_id": pending.id,
                                       "person_id": first_id, "person_slug": "alpha",
                                       "person_display_name": "Alpha",
                                       "shift_date": pending.shift_date.isoformat(),
                                       "chase_state": "needs_chase"}]
    people = get(client, "/people", headers)
    assert people["total"] == 2
    assert [item["id"] for item in people["items"]] == [second_id, first_id]
    for item in people["items"]:
        assert set(item) == PERSON_FIELDS
        assert isinstance(item["created_at"], str)
    assert get(client, "/people?active_only=true", headers) == {"items": [people["items"][1]], "total": 1}
    profile = get(client, f"/people/{first_id}", headers)
    assert {key: profile[key] for key in PERSON_FIELDS} == people["items"][1]
    assert profile["activity_counts"] == {"evaluations": 2, "feedback": 2, "reports": 4, "attendance": 2}
    performance = get(client, "/performance", headers)
    assert performance == {"items": [
        {"person_id": second_id, "slug": "beta", "display_name": "Beta", "active": False,
         "evaluation_count": 1, "latest_rating": None, "feedback_count": 1},
        {"person_id": first_id, "slug": "alpha", "display_name": "Alpha", "active": True,
         "evaluation_count": 1, "latest_rating": 83.0, "feedback_count": 1},
    ], "totals": {"people_count": 2, "evaluation_count": 2, "feedback_count": 2}}
    assert get(client, f"/performance?person_id={first_id}", headers) == {
        "items": [performance["items"][1]], "totals": {"people_count": 1, "evaluation_count": 1, "feedback_count": 1},
    }
    assert get(client, "/performance?person_id=999999", headers) == {
        "items": [], "totals": {"people_count": 0, "evaluation_count": 0, "feedback_count": 0},
    }
    assert get(client, "/performance?days=365", headers)["totals"] == {
        "people_count": 2, "evaluation_count": 3, "feedback_count": 3,
    }
    detail = get(client, f"/performance/{first_id}", headers)
    assert detail["person_id"] == first_id
    assert detail["evaluation_count"] == detail["feedback_count"] == 2
    assert detail["latest_rating"] == 83.0
    assert [row["composite_score"] for row in detail["evaluations"]] == [83, 65]
    assert detail["evaluations"][0]["what"] == "Delivered"
    assert [row["note"] for row in detail["feedback"]] == ["Real feedback", "Old feedback"]
    assert all(row["person_id"] == first_id for row in detail["evaluations"] + detail["feedback"])


@pytest.mark.parametrize("days", (0, -1, 366, "bad"))
def test_performance_bounds(w3_env, days):
    client, _, settings = w3_env
    response = client.get(PREFIX + f"/performance?days={days}", headers=user_headers(settings, "admin"))
    assert_envelope(response, 422, message="Request validation failed", code="VALIDATION_ERROR")


def test_performance_window_boundaries_and_people_without_activity(seeded):
    client, db, settings, first_id, _ = seeded
    today = business_today(settings)
    empty = Person(slug="empty", display_name="No activity")
    db.add(empty)
    for age, score in ((29, 72), (30, 70), (-1, 99)):
        day = today - timedelta(days=age)
        db.add(Evaluation(person_id=first_id, period_start=day, period_end=day, grade="Good", composite_score=score))
        db.add(Feedback(person_id=first_id, feedback_date=day, note=f"Age {age}"))
    db.commit()
    headers = user_headers(settings, "admin")
    result = get(client, f"/performance?person_id={first_id}&days=30", headers)
    assert result["items"][0]["evaluation_count"] == result["items"][0]["feedback_count"] == 2
    assert result["items"][0]["latest_rating"] == 83.0
    assert get(client, f"/performance?person_id={first_id}&days=1", headers)["totals"] == {
        "people_count": 1, "evaluation_count": 1, "feedback_count": 1,
    }
    item = get(client, f"/performance?person_id={empty.id}", headers)["items"][0]
    assert item["evaluation_count"] == item["feedback_count"] == 0
    assert item["latest_rating"] is None
    detail = get(client, f"/performance/{empty.id}", headers)
    assert detail["evaluations"] == detail["feedback"] == []


@pytest.mark.parametrize("auth", ("cookie", "bearer"))
def test_seeded_administration_counts_and_safe_user_fields(w3_env, auth):
    client, db, settings = w3_env
    now = utc_now()
    disabled = User(username="disabled", display_name="Disabled", role="admin", active=False,
                    must_change_password=True, password_hash="not-a-login-hash", last_login_at=now)
    db.add(disabled)
    db.flush()
    admin_id = db.scalar(select(User.id).where(User.username == "admin"))
    for index, (user_id, expired, revoked) in enumerate([
        (admin_id, False, False), (admin_id, True, False), (admin_id, False, True), (disabled.id, False, False),
    ]):
        db.add(AuthSession(user_id=user_id, token_hash=f"{index:064x}", csrf_hash="0" * 64,
                           created_at=now, last_used_at=now, expires_at=now + timedelta(days=-1 if expired else 1),
                           revoked_at=now if revoked else None))
    db.commit()
    headers = user_headers(settings, "admin") if auth == "bearer" else {}
    if auth == "cookie":
        cookie_login(client, "admin")
    overview = get(client, "/administration/overview", headers)
    assert overview == {"users_total": 4, "active_users": 3, "admins_count": 2,
                        "active_sessions_count": 1 + int(auth == "cookie"),
                        "role_area_map": {role: expected_areas(role) for role in ("admin", "manager", "viewer")}}
    users = get(client, "/administration/users", headers)
    assert users["total"] == len(users["items"]) == 4
    for user in users["items"]:
        assert set(user) == USER_FIELDS
        assert get(client, f'/administration/users/{user["id"]}', headers) == user
    detail = get(client, f"/administration/users/{disabled.id}", headers)
    assert detail["active"] is False
    assert detail["must_change_password"] is True
    assert isinstance(detail["last_login_at"], str)

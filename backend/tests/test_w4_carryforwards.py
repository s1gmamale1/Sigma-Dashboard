"""Built: W3 review carry-forwards — races, no-store, business-timezone reads, redacted
sync failures and the cookie-session change-password contract.

The concurrency tests run against a *file-backed* SQLite database (one connection per
thread), because the in-memory `db_engine` fixture shares a single connection through
`StaticPool` and therefore cannot reproduce a two-transaction race at all.
"""

import threading
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app import routes, services
from backend.app.auth import AUTH_STATE_HEADER, AUTH_STATE_PASSWORD_CHANGE, check_password, hash_password
from backend.app.db import Base, utc_now
from backend.app.models import Goal, GoalLog, SheetSyncRun, User
from backend.app.platform.read_routes import business_today
from backend.app.platform.sessions import CSRF_HEADER, SESSION_COOKIE
from backend.app.redaction import IMPORT_FAILED
from backend.app.schemas import ChangePasswordRequest, ViperGoalUpsert
from backend.tests._pg_helper import requires_pg
from backend.tests.conftest import (
    COOKIE_PASSWORD,
    PASSWORD_HASH,
    assert_envelope,
    cookie_login,
    user_headers,
)
from backend.tests.test_w3_permissions import w3_env as w3_env  # noqa: PLC0414 -- pytest fixture export

PREFIX = "/api/v1/platform"
NEW_PASSWORD = "synthetic-new-password-9"


# --------------------------------------------------------------------------- #
# 4. Cache-Control: no-store on every platform read, successes and errors alike.
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("path", [
    "/home", "/performance", "/performance/1", "/people", "/people/1",
    "/administration/overview", "/administration/users", "/administration/users/1",
    "/auth/session",
])
def test_platform_reads_are_no_store_on_success_and_on_error(w3_env, path):
    client, _, settings = w3_env
    for headers, expected in ((user_headers(settings, "admin"), (200, 404)), ({}, (401,))):
        response = client.get(PREFIX + path, headers=headers)
        assert response.status_code in expected, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["pragma"] == "no-cache"


def test_platform_validation_and_forbidden_errors_are_no_store(w3_env):
    client, _, settings = w3_env
    bad = client.get(PREFIX + "/performance?days=0", headers=user_headers(settings, "admin"))
    assert_envelope(bad, 422, message="Request validation failed", code="VALIDATION_ERROR")
    assert bad.headers["cache-control"] == "no-store"
    # An area a viewer cannot reach answers with the generic 404 (W3 behaviour, unchanged).
    denied = client.get(PREFIX + "/administration/overview", headers=user_headers(settings, "viewer"))
    assert denied.status_code == 404
    assert denied.headers["cache-control"] == "no-store"


# --------------------------------------------------------------------------- #
# 5. "today" is the business timezone's today, not UTC's.
# --------------------------------------------------------------------------- #

def test_business_today_follows_configured_timezone(w3_env):
    _, _, settings = w3_env
    assert settings.timezone == "Asia/Tashkent"
    assert business_today(settings) == utc_now().astimezone(__import__("zoneinfo").ZoneInfo(settings.timezone)).date()
    assert business_today(settings.model_copy(update={"timezone": "UTC"})) == utc_now().date()
    # An unknown zone degrades to UTC instead of 500-ing the read.
    assert business_today(settings.model_copy(update={"timezone": "Not/AZone"})) == utc_now().date()


def test_home_and_performance_windows_use_business_today(w3_env, monkeypatch):
    """A report dated the business "today" counts even when UTC is still on the day before
    (and vice versa): the window must move with Asia/Tashkent, not with UTC."""
    client, db, settings = w3_env
    from backend.app.models import Person, Report

    local_today = business_today(settings)
    person = Person(slug="tz-person", display_name="TZ Person")
    db.add(person)
    db.flush()
    db.add_all([
        Report(person_id=person.id, report_date=local_today, summary="Local today"),
        Report(person_id=person.id, report_date=local_today - timedelta(days=6), summary="Window edge"),
        Report(person_id=person.id, report_date=local_today - timedelta(days=7), summary="Outside"),
        Report(person_id=person.id, report_date=local_today + timedelta(days=1), summary="Local tomorrow"),
    ])
    db.commit()
    data = assert_envelope(client.get(PREFIX + "/home", headers=user_headers(settings, "admin")), 200)["data"]
    assert data["summary"]["recent_reports_7d"] == 2


# --------------------------------------------------------------------------- #
# 6. The attendance sync never stores or returns raw exception text.
# --------------------------------------------------------------------------- #

def test_attendance_sync_failure_stores_only_a_controlled_message(w3_env, monkeypatch):
    client, db, settings = w3_env
    secret_text = "token=synthetic-leaky-credential-abc123 at https://sheets.example/v4"

    def _boom(*_args, **_kwargs):
        raise RuntimeError(secret_text)

    # Configured, so the sync reaches the Google client and fails *there* (the unconfigured
    # branch has its own fixed message and nothing to redact).
    configured = settings.model_copy(update={
        "google_credentials_path": "/nonexistent/synthetic-creds.json", "google_sheet_id": "synthetic-sheet",
    })
    monkeypatch.setattr(services, "get_settings", lambda: configured)
    monkeypatch.setattr(services, "Credentials", type("C", (), {"from_service_account_file": staticmethod(_boom)}))
    run = services.sync_attendance_to_sheet(db)
    db.commit()
    assert run.status == "failed"
    assert run.error_message == IMPORT_FAILED
    assert "synthetic-leaky-credential" not in (run.error_message or "")
    stored = db.scalars(select(SheetSyncRun.error_message)).all()
    assert all("synthetic-leaky-credential" not in (message or "") for message in stored)
    response = client.post("/api/v1/sheets/sync/attendance", headers=user_headers(settings, "admin"))
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert set(body) >= {"status", "error_message"}
    assert body["status"] == "failed"
    assert body["error_message"] == IMPORT_FAILED
    assert secret_text not in response.text


# --------------------------------------------------------------------------- #
# 7. Cookie-session change-password contract.
# --------------------------------------------------------------------------- #

def _temp_password_user(db) -> User:
    user = User(
        username="tempuser", display_name="Temp User", role="manager",
        password_hash=PASSWORD_HASH, active=True, must_change_password=True,
    )
    db.add(user)
    db.commit()
    return user


def test_change_password_works_while_password_change_is_required(w3_env):
    client, db, settings = w3_env
    _temp_password_user(db)
    csrf = cookie_login(client, "tempuser")
    # The gate blocks the ordinary reads for this account...
    gated = client.get(PREFIX + "/home")
    assert gated.status_code == 403
    assert gated.headers[AUTH_STATE_HEADER] == AUTH_STATE_PASSWORD_CHANGE
    assert gated.headers["access-control-expose-headers"] == AUTH_STATE_HEADER
    assert "PASSWORD_CHANGE_REQUIRED" in gated.json()["error"]["message"]
    # ...but not the change-password route itself.
    response = client.post(
        PREFIX + "/auth/change-password",
        json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        headers={CSRF_HEADER: csrf},
    )
    body = assert_envelope(response, 200)
    assert body["data"] == {"password_changed": True}
    assert response.headers["cache-control"] == "no-store"
    # Every session is revoked and both cookies cleared, so the caller must sign in again.
    assert client.get(PREFIX + "/auth/session").status_code == 401
    user = db.scalar(select(User).where(User.username == "tempuser"))
    db.refresh(user)
    assert user.must_change_password is False
    assert check_password(NEW_PASSWORD, user.password_hash)
    assert not check_password(COOKIE_PASSWORD, user.password_hash)


def test_change_password_requires_csrf_and_a_session(w3_env):
    client, db, settings = w3_env
    _temp_password_user(db)
    payload = {"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD}
    anonymous = client.post(PREFIX + "/auth/change-password", json=payload)
    assert_envelope(anonymous, 401, message="Missing bearer token")
    cookie_login(client, "tempuser")
    missing_csrf = client.post(PREFIX + "/auth/change-password", json=payload)
    assert_envelope(missing_csrf, 403, message="CSRF token missing or invalid")
    user = db.scalar(select(User).where(User.username == "tempuser"))
    db.refresh(user)
    assert check_password(COOKIE_PASSWORD, user.password_hash)


def test_change_password_refuses_a_bearer_only_caller(w3_env):
    """Cookie + CSRF is the only way into the platform route; bearer callers keep the
    legacy `/api/v1/auth/change-password`."""
    client, db, settings = w3_env
    _temp_password_user(db)
    bearer = client.post(
        PREFIX + "/auth/change-password",
        json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        headers=user_headers(settings, "manager"),
    )
    assert_envelope(bearer, 401, message="Session cookie required")
    assert bearer.headers["cache-control"] == "no-store"
    # A cookie session whose CSRF header is swapped for a bearer token is still refused.
    cookie_login(client, "tempuser")
    mixed = client.post(
        PREFIX + "/auth/change-password",
        json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        headers=user_headers(settings, "manager"),
    )
    assert_envelope(mixed, 401, message="Session cookie required")
    for username in ("manager", "tempuser"):
        user = db.scalar(select(User).where(User.username == username))
        db.refresh(user)
        assert check_password(COOKIE_PASSWORD, user.password_hash)


def test_auth_state_header_survives_the_envelope_exception_handler(w3_env):
    """The gate's 403 is rendered by main.py's HTTPException handler, which must keep the
    exception's own headers — on the legacy surfaces too, where no middleware adds them."""
    client, db, settings = w3_env
    _temp_password_user(db)
    cookie_login(client, "tempuser")
    legacy = client.get("/api/v1/attendance/today")
    assert legacy.status_code == 403
    assert legacy.headers[AUTH_STATE_HEADER] == AUTH_STATE_PASSWORD_CHANGE
    assert "PASSWORD_CHANGE_REQUIRED" in legacy.json()["error"]["message"]
    # An ordinary 403 carries no auth-state marker to confuse the client with.
    ordinary = client.get("/api/v1/users", headers=user_headers(settings, "viewer"))
    assert ordinary.status_code == 403
    assert AUTH_STATE_HEADER.lower() not in ordinary.headers


def test_change_password_rejects_wrong_current_and_oversized_new(w3_env):
    client, db, settings = w3_env
    _temp_password_user(db)
    csrf = cookie_login(client, "tempuser")
    wrong = client.post(
        PREFIX + "/auth/change-password",
        json={"current_password": "synthetic-not-the-password", "new_password": NEW_PASSWORD},
        headers={CSRF_HEADER: csrf},
    )
    assert_envelope(wrong, 400, message="Current password is incorrect")
    assert wrong.headers["cache-control"] == "no-store"
    too_long = client.post(
        PREFIX + "/auth/change-password",
        json={"current_password": COOKIE_PASSWORD, "new_password": "é" * 40},  # 80 UTF-8 bytes
        headers={CSRF_HEADER: csrf},
    )
    assert_envelope(
        too_long, 422, message="Password is too long for bcrypt; use 72 UTF-8 bytes or fewer.",
    )
    invalid = client.post(
        PREFIX + "/auth/change-password",
        json={"current_password": COOKIE_PASSWORD, "new_password": "short"},
        headers={CSRF_HEADER: csrf},
    )
    assert_envelope(invalid, 422, message="Request validation failed", code="VALIDATION_ERROR")
    # Still the original password after every rejection, and the session still works.
    user = db.scalar(select(User).where(User.username == "tempuser"))
    db.refresh(user)
    assert check_password(COOKIE_PASSWORD, user.password_hash)
    assert client.get(PREFIX + "/auth/session").status_code == 200


def test_legacy_change_password_route_is_unchanged(w3_env):
    """The bearer route keeps its MeOut body and its own 400/422 behaviour."""
    client, db, settings = w3_env
    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": COOKIE_PASSWORD, "new_password": NEW_PASSWORD},
        headers=user_headers(settings, "manager"),
    )
    body = assert_envelope(response, 200)
    assert body["data"]["username"] == "manager"
    assert body["data"]["must_change_password"] is False
    assert set(body["data"]) == {"username", "display_name", "role", "permissions", "must_change_password"}


# --------------------------------------------------------------------------- #
# 1-3. Races. File-backed SQLite: one real connection (and transaction) per thread.
# --------------------------------------------------------------------------- #

def test_goallog_dedupe_only_compares_the_latest_log(w3_env):
    """A, B, A keeps three rows; A, A keeps one (sequential, through the service)."""
    _, db, _ = w3_env
    sends = ["A", "A", "B", "A"]
    for body in sends:
        services.upsert_goal(db, ViperGoalUpsert(slug="latest-only", title="Latest only", progress_log=body))
        db.commit()
    goal_id = db.scalar(select(Goal.id).where(Goal.slug == "latest-only"))
    bodies = db.scalars(select(GoalLog.body).where(GoalLog.goal_id == goal_id).order_by(GoalLog.id)).all()
    assert bodies == ["A", "B", "A"]


@pytest.fixture
def file_engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}")
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _run(*targets, timeout=30):
    errors: list[BaseException] = []

    def wrap(fn):
        def inner():
            try:
                fn()
            except BaseException as exc:  # pragma: no cover - re-raised below
                errors.append(exc)
        return inner

    threads = [threading.Thread(target=wrap(fn)) for fn in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=timeout)
    assert not any(thread.is_alive() for thread in threads), "a racing thread did not finish"
    return errors


def test_password_self_change_loses_race_to_admin_reset_on_sqlite(file_engine, monkeypatch):
    """SQLite has no FOR UPDATE, so the self-change is only safe because it writes with a
    compare-and-swap on the hash it verified. An admin reset that commits inside the bcrypt
    window must win, and the self-change must 401 rather than reinstate the old password."""
    reset_password = "synthetic-admin-reset-pw"
    with Session(file_engine) as db:
        db.add(User(
            username="racer", display_name="Racer", role="manager",
            password_hash=PASSWORD_HASH, active=True, must_change_password=False,
        ))
        db.commit()

    read_done = threading.Event()
    reset_done = threading.Event()
    real_check = routes.check_password

    def slow_check(password, password_hash):
        result = real_check(password, password_hash)
        read_done.set()  # the self-change has read + verified the old hash
        assert reset_done.wait(20), "admin reset never committed"
        return result

    monkeypatch.setattr(routes, "check_password", slow_check)
    outcome: list = []

    def self_change():
        with Session(file_engine) as db:
            user = db.scalar(select(User).where(User.username == "racer"))
            try:
                routes.apply_password_change(
                    db, user,
                    ChangePasswordRequest(current_password=COOKIE_PASSWORD, new_password=NEW_PASSWORD),
                )
                outcome.append(200)
            except HTTPException as exc:
                outcome.append(exc.status_code)

    def admin_reset():
        assert read_done.wait(20), "self-change never read the row"
        with Session(file_engine) as db:
            user = db.scalar(select(User).where(User.username == "racer"))
            user.password_hash = hash_password(reset_password)
            user.must_change_password = True
            db.commit()
        reset_done.set()

    errors = _run(self_change, admin_reset)
    assert not errors, errors
    assert outcome == [401]
    with Session(file_engine) as db:
        user = db.scalar(select(User).where(User.username == "racer"))
        assert check_password(reset_password, user.password_hash), "the admin reset was overwritten"
        assert not check_password(NEW_PASSWORD, user.password_hash)
        assert user.must_change_password is True


def test_concurrent_goallog_resends_insert_one_row_on_sqlite(file_engine):
    """Two overlapping identical resends of the same goal must leave exactly one log."""
    payload = {"slug": "race-goal", "title": "Race goal", "progress_log": "Same milestone"}
    with Session(file_engine) as db:
        services.upsert_goal(db, ViperGoalUpsert(slug="race-goal", title="Race goal"))
        db.commit()

    barrier = threading.Barrier(2)

    def resend():
        with Session(file_engine, autoflush=False) as db:
            barrier.wait(timeout=20)
            services.upsert_goal(db, ViperGoalUpsert(**payload))
            db.commit()

    errors = _run(resend, resend)
    assert not errors, errors
    with Session(file_engine) as db:
        goal_id = db.scalar(select(Goal.id).where(Goal.slug == "race-goal"))
        bodies = db.scalars(select(GoalLog.body).where(GoalLog.goal_id == goal_id).order_by(GoalLog.id)).all()
    assert bodies == ["Same milestone"]


def test_concurrent_new_slugs_on_sqlite_create_one_goal(file_engine):
    """Same race, but for a slug that does not exist yet: one row, no exception."""
    barrier = threading.Barrier(2)

    def create():
        with Session(file_engine, autoflush=False) as db:
            barrier.wait(timeout=20)
            services.upsert_goal(db, ViperGoalUpsert(slug="fresh-goal", title="Fresh goal"))
            db.commit()

    errors = _run(create, create)
    assert not errors, errors
    with Session(file_engine) as db:
        assert len(db.scalars(select(Goal).where(Goal.slug == "fresh-goal")).all()) == 1


@requires_pg
def test_concurrent_new_slug_insert_does_not_500_on_postgres(db_engine):
    """PG17: the loser of the unique-index race recovers inside its SAVEPOINT and continues
    as an update of the winner's row (the W3 review's 500)."""
    assert db_engine.dialect.name == "postgresql"
    barrier = threading.Barrier(2)
    titles = {0: "Writer zero", 1: "Writer one"}

    def create(index):
        def inner():
            with Session(db_engine, autoflush=False) as db:
                barrier.wait(timeout=20)
                services.upsert_goal(db, ViperGoalUpsert(
                    slug="pg-race-goal", title=titles[index], progress_log=f"Log {index}",
                ))
                db.commit()
        return inner

    errors = _run(create(0), create(1))
    assert not errors, errors
    with Session(db_engine) as db:
        goals = db.scalars(select(Goal).where(Goal.slug == "pg-race-goal")).all()
        assert len(goals) == 1
        assert goals[0].title in titles.values()
        bodies = db.scalars(select(GoalLog.body).where(GoalLog.goal_id == goals[0].id)).all()
        assert sorted(bodies) == ["Log 0", "Log 1"]

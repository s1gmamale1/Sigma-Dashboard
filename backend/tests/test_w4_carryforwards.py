"""Built: W3 review carry-forwards — races, no-store, business-timezone reads, redacted
sync failures and the cookie-session change-password contract.

The concurrency tests run against a *file-backed* SQLite database (one connection per
thread), because the in-memory `db_engine` fixture shares a single connection through
`StaticPool` and therefore cannot reproduce a two-transaction race at all.
"""

import re
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import main, routes, services
from backend.app.auth import (
    AUTH_STATE_HEADER,
    AUTH_STATE_PASSWORD_CHANGE,
    RequestCredential,
    check_password,
    hash_password,
)
from backend.app.db import Base, get_db, utc_now
from backend.app.models import Goal, GoalLog, SheetSyncRun, User
from backend.app.platform import read_routes
from backend.app.platform.read_routes import business_today
from backend.app.platform.sessions import CSRF_HEADER, hash_token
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


def test_unhandled_platform_failure_is_a_controlled_no_store_envelope(w3_env, monkeypatch):
    """An exception escaping a platform dependency must not leak as Starlette's plaintext
    "Internal Server Error" with no cache headers, and must not put the exception's own text
    into the server log either — only its class name and `file:line:function` frames.

    The log call is captured by patching `main.logger.error` rather than through `caplog`:
    `migrations/env.py` runs `fileConfig()` at import time with the default
    `disable_existing_loggers=True`, which switches `uvicorn.error` off for the rest of the
    session, so a caplog-based assertion passes alone and fails in the full suite.
    """
    client, _, settings = w3_env
    canary = "synthetic-canary-value"
    calls: list[tuple[tuple, dict]] = []

    def exploding_db():
        raise RuntimeError(f"connection failed: {canary}")

    monkeypatch.setattr(main.logger, "error", lambda *args, **kwargs: calls.append((args, kwargs)))
    client.app.dependency_overrides[get_db] = exploding_db
    response = client.get(PREFIX + "/home", headers=user_headers(settings, "admin"))

    body = assert_envelope(response, 500, message=main.PLATFORM_INTERNAL_ERROR, code="INTERNAL_ERROR")
    assert body["data"] is None
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert canary not in response.text
    assert "RuntimeError" not in response.text

    # Exactly one controlled log line, rendered the way logging would render it.
    assert len(calls) == 1, calls
    args, kwargs = calls[0]
    rendered = args[0] % args[1:]
    assert kwargs == {}  # no exc_info=True, no stack_info, no extra
    assert "exc_info" not in rendered
    assert "GET" in rendered
    assert "/api/v1/platform/home" in rendered  # the route template, not a concrete id path
    assert "RuntimeError" in rendered  # the class name is kept: still diagnosable
    assert f"{Path(__file__).name}:" in rendered  # at least one file:line:function frame
    assert re.search(r"\.py:\d+:\w+", rendered)
    # The exception's own text — and anything it carried — never reaches the log.
    assert canary not in rendered
    assert "connection failed" not in rendered


def test_unhandled_failure_outside_platform_is_unchanged(w3_env):
    """Only /api/v1/platform is converted; the legacy surfaces keep Starlette's behaviour
    (TestClient re-raises it) so this change cannot alter the existing app's contract."""
    client, _, settings = w3_env

    def exploding_db():
        raise RuntimeError("synthetic legacy failure")

    client.app.dependency_overrides[get_db] = exploding_db
    with pytest.raises(RuntimeError, match="synthetic legacy failure"):
        client.get("/api/v1/attendance/today", headers=user_headers(settings, "admin"))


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
    """Freeze the clock on a UTC/local date boundary — 2026-06-01 20:30Z is already
    2026-06-02 01:30 in Asia/Tashkent — and check both reads. The rows are chosen so the
    UTC reading and the business-timezone reading give *different* answers: under UTC,
    Home would count 1 report (05-26) and Performance would grade on the 05-26 evaluation.
    """
    client, db, settings = w3_env
    from backend.app.models import Evaluation, Person, Report

    frozen = datetime(2026, 6, 1, 20, 30, tzinfo=UTC)  # UTC date 06-01, Tashkent date 06-02
    monkeypatch.setattr(read_routes, "utc_now", lambda: frozen)
    assert business_today(settings) != frozen.date()
    assert business_today(settings) == date(2026, 6, 2)

    first = Person(slug="tz-person", display_name="TZ Person")
    second = Person(slug="tz-other", display_name="TZ Other")
    db.add_all([first, second])
    db.flush()
    db.add_all([
        # Local today (UTC tomorrow): inside the local window, "future" under UTC.
        Report(person_id=first.id, report_date=date(2026, 6, 2), summary="Local today"),
        Report(person_id=second.id, report_date=date(2026, 6, 2), summary="Local today, other person"),
        # UTC's window start, one day before the local window opens (05-27).
        Report(person_id=first.id, report_date=date(2026, 5, 26), summary="UTC-only window edge"),
        # Local tomorrow: future either way.
        Report(person_id=first.id, report_date=date(2026, 6, 3), summary="Local tomorrow"),
        Evaluation(person_id=first.id, period_start=date(2026, 6, 2), period_end=date(2026, 6, 2),
                   grade="Good", composite_score=91),
        Evaluation(person_id=first.id, period_start=date(2026, 5, 26), period_end=date(2026, 5, 26),
                   grade="Under", composite_score=60),
    ])
    db.commit()

    home_data = assert_envelope(
        client.get(PREFIX + "/home", headers=user_headers(settings, "admin")), 200,
    )["data"]
    assert home_data["summary"]["recent_reports_7d"] == 2  # both 06-02 rows, not the 05-26 one

    performance_data = assert_envelope(
        client.get(PREFIX + f"/performance?person_id={first.id}&days=7",
                   headers=user_headers(settings, "admin")), 200,
    )["data"]
    assert performance_data["totals"] == {"people_count": 1, "evaluation_count": 1, "feedback_count": 0}
    assert performance_data["items"][0]["latest_rating"] == 91.0  # 60.0 under a UTC "today"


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
    # W4 widened the exposed set (ETag / Idempotency-Replayed / Retry-After for the
    # delivery API); the auth-state header the SPA gates on must still be in it.
    exposed = [name.strip() for name in gated.headers["access-control-expose-headers"].split(",")]
    assert AUTH_STATE_HEADER in exposed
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
                # The credential this request authenticated with, captured from the
                # pre-reset hash exactly as the auth dependency would have. With the W5
                # recheck in place the self-change now loses this race one step earlier
                # — at the recheck rather than at the compare-and-swap — but with the
                # same 401 and the same stored outcome, and the CAS stays as the guard
                # for the remaining window between that read and the write.
                routes.apply_password_change(
                    db, user,
                    ChangePasswordRequest(current_password=COOKIE_PASSWORD, new_password=NEW_PASSWORD),
                    credential=RequestCredential(
                        kind="bearer", user_id=user.id,
                        password_hash_digest=hash_token(user.password_hash),
                        expires_at=utc_now() + timedelta(hours=1),
                    ),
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
def test_concurrent_new_slug_insert_recovers_in_its_savepoint_on_postgres(db_engine):
    """PG17: the loser of the unique-index race recovers inside its SAVEPOINT and continues
    as an update of the winner's row (the W3 review's 500).

    The interleaving is forced rather than raced, so the savepoint path is guaranteed to
    execute: writer A inserts and *holds* its transaction open, writer B then runs the whole
    upsert — its existence check cannot see A's uncommitted row, so its INSERT blocks on the
    unique index until A commits and is then rejected. Only the savepoint recovery can turn
    that into B updating A's row, which is exactly what the final assertions pin down.
    """
    assert db_engine.dialect.name == "postgresql"
    slug = "pg-race-goal"
    started = threading.Event()
    result: dict = {}
    unique_violations: list[str] = []

    def _record_error(context):
        """Proof that the INSERT really hit the unique index, not just that the row is one."""
        if isinstance(context.sqlalchemy_exception, IntegrityError):
            unique_violations.append(type(context.original_exception).__name__)

    event.listen(db_engine, "handle_error", _record_error)
    try:
        with Session(db_engine, autoflush=False) as writer_a:
            a_pid = writer_a.execute(text("SELECT pg_backend_pid()")).scalar_one()
            goal_a = services.upsert_goal(db=writer_a, payload=ViperGoalUpsert(
                slug=slug, title="Writer A", progress_log="Log A",
            ))
            writer_a.flush()
            a_id = goal_a.id  # inserted, NOT yet committed: invisible to writer B

            def writer_b():
                with Session(db_engine, autoflush=False) as db:
                    result["pid"] = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    started.set()
                    goal = services.upsert_goal(db, ViperGoalUpsert(
                        slug=slug, title="Writer B", progress_log="Log B",
                    ))
                    result["id"] = goal.id
                    db.commit()

            thread = threading.Thread(target=writer_b)
            thread.start()
            try:
                # Wait until *this* backend is parked on *A's* backend — not merely until
                # some ungranted lock exists somewhere in the cluster — so A's commit below
                # is demonstrably what releases B's INSERT.
                assert started.wait(10)
                blocking = text("SELECT :a_pid = ANY(pg_blocking_pids(:b_pid))")
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if writer_a.execute(blocking, {"a_pid": a_pid, "b_pid": result["pid"]}).scalar_one():
                        break
                    time.sleep(0.1)
                else:  # pragma: no cover - diagnosed by the assertions below
                    pytest.fail("writer B never blocked on writer A")
                writer_a.commit()
            finally:
                thread.join(timeout=30)
            assert not thread.is_alive(), "writer B never finished"
    finally:
        event.remove(db_engine, "handle_error", _record_error)

    # The savepoint recovery path ran: B's INSERT was rejected by the unique index and B
    # adopted A's row instead of creating its own.
    assert unique_violations, "writer B's INSERT never conflicted — the savepoint path was skipped"
    assert result["id"] == a_id
    with Session(db_engine) as db:
        goals = db.scalars(select(Goal).where(Goal.slug == slug)).all()
        assert len(goals) == 1
        assert goals[0].id == a_id
        assert goals[0].title == "Writer B"  # the loser still applied its update
        bodies = db.scalars(
            select(GoalLog.body).where(GoalLog.goal_id == a_id).order_by(GoalLog.id)
        ).all()
        assert bodies == ["Log A", "Log B"]

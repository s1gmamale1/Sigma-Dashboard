import pytest

from backend.app.main import app


@pytest.fixture(autouse=True)
def _clear_dependency_overrides():
    """The FastAPI `app` is a module-level singleton shared by every test. Some tests
    install `app.dependency_overrides` (e.g. to stub auth or the DB session); clear
    them after each test so overrides never leak across files and silently disable
    auth enforcement in a later test."""
    yield
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# Shared fixtures and helpers.
# --------------------------------------------------------------------------- #

from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import attendance_sheet, ratelimit
from backend.app import db as app_db
from backend.app.auth import create_access_token, hash_password
from backend.app.bootstrap import seed_db
from backend.app.config import Settings, get_settings
from backend.app.db import Base, get_db
from backend.app.main import create_app
from backend.app.models import Person, User
from backend.tests._pg_helper import (
    make_engine,
    migrate_to_head,
    pg_url_from_env,
    throwaway_database,
    truncate_all,
)

# --------------------------------------------------------------------------- #
# Database engine fixtures.
#
# By default every test gets its own in-memory SQLite database, which is what
# keeps the suite fast. Set ``SIGMA_TEST_PG_URL`` and the same tests run against
# a real PostgreSQL server instead: one throwaway database per pytest session,
# built by ``alembic upgrade head`` (the production schema, named CHECK
# constraints and all) and truncated between tests.
#
# See backend/tests/_pg_helper.py for why the configured URL is only ever a
# maintenance connection and is never itself migrated, dropped or re-schema'd.
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="session")
def pg_test_url() -> Iterator[URL | None]:
    """The throwaway PostgreSQL database for this session, or None on SQLite."""
    __tracebackhide__ = True
    if pg_url_from_env() is None:
        yield None
        return
    with throwaway_database() as url:
        migrate_to_head(url)
        yield url


@pytest.fixture(scope="session")
def pg_engine(pg_test_url: URL | None) -> Iterator[Engine | None]:
    """One engine against the migrated throwaway database, or None on SQLite.

    Session-scoped on purpose: ``upgrade head`` is far too slow to repeat per
    test, so the schema is built once and the *data* is reset per test.
    """
    __tracebackhide__ = True
    if pg_test_url is None:
        yield None
        return
    engine = make_engine(pg_test_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_engine(
    pg_engine: Engine | None,
    pg_test_url: URL | None,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Engine]:
    """An engine on an empty database for exactly one test.

    PostgreSQL: the session's throwaway database, truncated before the test
    runs. Truncating up front rather than afterwards means a test that fails
    mid-transaction leaves its rows behind for inspection instead of taking the
    cleanup down with it. The minted database name is passed to ``truncate_all``
    so the guard can demand that exact name back from ``current_database()``,
    rather than settling for "starts with a fixture prefix".

    SQLite: a fresh in-memory database created from ``Base.metadata``.
    ``StaticPool`` + ``check_same_thread=False`` keep the single in-memory
    database visible to TestClient's worker thread.

    ``backend.app.db.engine``/``SessionLocal`` are repointed at it as well.
    Tests drive the app through ``app.dependency_overrides[get_db]``, which is
    the only consumer of ``SessionLocal``, so this changes nothing today — it
    just means a route or helper that ever reaches for the module-level engine
    directly hits the test database instead of the app's default
    ``sqlite:///./dashboard.db``.
    """
    __tracebackhide__ = True
    if pg_engine is None:
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
    else:
        assert pg_test_url is not None and pg_test_url.database
        truncate_all(pg_engine, pg_test_url.database)
        engine = pg_engine

    monkeypatch.setattr(app_db, "engine", engine)
    monkeypatch.setattr(
        app_db,
        "SessionLocal",
        sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False),
    )
    try:
        yield engine
    finally:
        # The shared PostgreSQL engine outlives the test; only SQLite's is ours.
        if pg_engine is None:
            engine.dispose()


# --------------------------------------------------------------------------- #
# Shared Viper contract fixtures/helpers (used by test_viper_contract.py and
# test_viper_allowlist.py).
# --------------------------------------------------------------------------- #

# Synthetic credentials only; never read runtime configuration or credential files.
VIPER_TOKEN = "synthetic-viper-contract-token"
WRONG_TOKEN = "synthetic-wrong-viper-token"
IMPORT_PATH = "/api/v1/attendance/import-sheet"
PERSON = {"slug": "contract-person", "display_name": "Contract Person"}
COOKIE_PASSWORD = "synthetic-cookie-password"
PASSWORD_HASH = "$2b$12$9hg.5MVbPHBFyLx4x2SHDe853wbz/q7pb03XPaHVWIS5vtDwZ1XrS"  # hash_password(COOKIE_PASSWORD); deterministic across conftest imports
ENDPOINTS = {
    "/api/v1/viper/attendance": {"person": PERSON, "shift_date": "2026-06-01"},
    "/api/v1/viper/report": {
        "person": PERSON, "report_date": "2026-06-01", "summary": "Synthetic report",
    },
    "/api/v1/viper/evaluation": {
        "person": PERSON, "period_start": "2026-06-01", "period_end": "2026-06-07",
        "grade": "Good",
    },
    "/api/v1/viper/feedback": {
        "person": PERSON, "feedback_date": "2026-06-01", "note": "Synthetic feedback",
    },
    "/api/v1/viper/goal": {"slug": "contract-goal", "title": "Synthetic goal"},
    "/api/v1/viper/project-condition": {"topic_id": "3", "summary": "Synthetic condition"},
    IMPORT_PATH: None,
}


@pytest.fixture
def viper_client(monkeypatch, db_engine):
    # `database_url` stays a harmless placeholder even on the PostgreSQL run:
    # nothing builds an engine from Settings at request time (`get_db` is
    # overridden below), and keeping the real URL out of Settings keeps any
    # credentials out of a failing test's `settings` repr.
    __tracebackhide__ = True
    settings = Settings(
        _env_file=None, viper_token=VIPER_TOKEN, jwt_secret="synthetic-contract-jwt-key",
        database_url="sqlite://", sheet_sync_enabled=False, google_credentials_path=None,
        hq_control_creds_path="", session_cookie_secure=False, frontend_dist_path="/nonexistent-contract-frontend",
    )
    with Session(db_engine) as db:
        seed_db(db)
        db.add(Person(**PERSON))
        for role in ("admin", "manager", "viewer"):
            db.add(User(
                username=role, display_name=role.title(), role=role,
                password_hash=PASSWORD_HASH, active=True,
                must_change_password=False,
            ))
        db.commit()
        ratelimit.reset()
        application = create_app()
        application.dependency_overrides[get_settings] = lambda: settings
        application.dependency_overrides[get_db] = lambda: (yield db)
        # Mock only the external fetch: the real importer persists the rows and sync run.
        monkeypatch.setattr(attendance_sheet, "_fetch_attendance_rows", lambda settings: [
            attendance_sheet.SheetAttendanceRow(
                PERSON["slug"], PERSON["display_name"], date(2026, 6, 1), "18:00", "", "On time",
            ),
        ])
        client = TestClient(application)  # No lifespan: never initialize the runtime database.
        try:
            yield client, settings
        finally:
            client.close()
            application.dependency_overrides.clear()


def assert_envelope(response, status_code, *, message=None, code="HTTP_ERROR"):
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert type(body) is dict
    assert set(body) == {"data", "meta", "error"}
    assert type(body["meta"]) is dict
    assert body["meta"] == {}
    if status_code == 200:
        assert type(body["data"]) is dict
        assert body["error"] is None
    else:
        assert body["data"] is None
        error = body["error"]
        assert type(error) is dict
        assert set(error) == {"code", "message", "details"}
        assert type(error["code"]) is str
        assert type(error["message"]) is str
        assert type(error["details"]) is dict
        assert error["code"] == code
        assert error["message"] == message
        if code != "VALIDATION_ERROR":
            assert error["details"] == {}
    return body


def cookie_login(client, username: str) -> str:
    """Sign in through the cookie-only platform login; return the session CSRF token."""
    response = client.post(
        "/api/v1/platform/auth/login", json={"username": username, "password": COOKIE_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["csrf_token"]


def user_headers(settings, role, *, password_hash=PASSWORD_HASH):
    token, _ = create_access_token(settings, role, role, password_hash=password_hash)
    return {"Authorization": f"Bearer {token}"}

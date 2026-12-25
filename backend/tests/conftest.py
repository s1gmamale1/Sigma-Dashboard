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
# Shared Viper contract fixtures/helpers (used by test_viper_contract.py and
# test_viper_allowlist.py).
# --------------------------------------------------------------------------- #

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app import attendance_sheet, ratelimit
from backend.app.auth import create_access_token, hash_password
from backend.app.bootstrap import seed_db
from backend.app.config import Settings, get_settings
from backend.app.db import Base, get_db
from backend.app.main import create_app
from backend.app.models import Person, User

# Synthetic credentials only; never read runtime configuration or credential files.
VIPER_TOKEN = "synthetic-viper-contract-token"
WRONG_TOKEN = "synthetic-wrong-viper-token"
IMPORT_PATH = "/api/v1/attendance/import-sheet"
PERSON = {"slug": "contract-person", "display_name": "Contract Person"}
COOKIE_PASSWORD = "synthetic-cookie-password"
PASSWORD_HASH = hash_password(COOKIE_PASSWORD)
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
def viper_client(monkeypatch):
    settings = Settings(
        _env_file=None, viper_token=VIPER_TOKEN, jwt_secret="synthetic-contract-jwt-key",
        database_url="sqlite://", sheet_sync_enabled=False, google_credentials_path=None,
        hq_control_creds_path="", session_cookie_secure=False, frontend_dist_path="/nonexistent-contract-frontend",
    )
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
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
    engine.dispose()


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


def user_headers(settings, role):
    token, _ = create_access_token(settings, role, role)
    return {"Authorization": f"Bearer {token}"}

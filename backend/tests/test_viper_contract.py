"""Pin Viper's public contract using real authentication and an isolated database."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app import attendance_sheet
from backend.app.auth import create_access_token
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
        hq_control_creds_path="", frontend_dist_path="/nonexistent-contract-frontend",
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
                password_hash="unused-in-token-contract-tests", active=True,
                must_change_password=False,
            ))
        db.commit()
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


def user_headers(settings, role):
    token, _ = create_access_token(settings, role, role)
    return {"Authorization": f"Bearer {token}"}


def test_contract_covers_every_registered_viper_endpoint(viper_client):
    client, _ = viper_client
    registered = {
        (method, route.path)
        for route in client.app.routes
        if route.path.startswith("/api/v1/viper/") or route.path == IMPORT_PATH
        for method in route.methods
    }
    assert registered == {("POST", path) for path in ENDPOINTS}


@pytest.mark.parametrize("path", ENDPOINTS)
@pytest.mark.parametrize("auth", ["valid", "missing", "wrong", "bearer", "empty"])
def test_viper_auth_and_response_envelope(viper_client, path, auth):
    client, _ = viper_client
    headers = {
        "valid": {"X-Viper-Token": VIPER_TOKEN},
        "missing": {},
        "wrong": {"X-Viper-Token": WRONG_TOKEN},
        "bearer": {"Authorization": f"Bearer {VIPER_TOKEN}"},
        "empty": {"X-Viper-Token": ""},
    }[auth]
    response = client.post(path, headers=headers, json=ENDPOINTS[path])
    if auth in {"valid", "bearer"}:
        body = assert_envelope(response, 200)
        data = body["data"]
        if path.endswith("project-condition"):
            assert data["topic_id"] == "3"
        else:
            assert type(data["id"]) is int
        if path == IMPORT_PATH:
            assert set(data) == {"id", "status", "started_at", "finished_at", "error_message"}
            assert data["status"] == "success"
            for field in ("started_at", "finished_at", "error_message"):
                assert type(data[field]) is str
    else:
        message = "Invalid Viper token"
        if path == IMPORT_PATH and auth in {"missing", "empty"}:
            message = "Missing bearer token"
        assert_envelope(response, 401, message=message)


@pytest.mark.parametrize("path", [path for path in ENDPOINTS if path != IMPORT_PATH])
def test_viper_validation_error_envelope(viper_client, path):
    client, _ = viper_client
    response = client.post(path, headers={"X-Viper-Token": VIPER_TOKEN}, json={})
    body = assert_envelope(
        response, 422, code="VALIDATION_ERROR", message="Request validation failed",
    )
    assert set(body["error"]["details"]) == {"errors"}
    errors = body["error"]["details"]["errors"]
    assert type(errors) is list and errors
    for error in errors:
        assert type(error) is dict
        assert type(error["type"]) is str
        assert type(error["loc"]) is list
        assert type(error["msg"]) is str


@pytest.mark.parametrize("role", ["admin", "manager", "viewer"])
@pytest.mark.parametrize("viper", [None, "wrong", "valid"])
def test_import_sheet_dual_auth_preserves_jwt_fallback(viper_client, role, viper):
    client, settings = viper_client
    headers = user_headers(settings, role)
    if viper is not None:
        headers["X-Viper-Token"] = VIPER_TOKEN if viper == "valid" else WRONG_TOKEN
    response = client.post(IMPORT_PATH, headers=headers)
    if role == "viewer" and viper != "valid":
        assert_envelope(response, 403, message="This account is read-only")
    else:
        body = assert_envelope(response, 200)
        assert body["data"]["status"] == "success"


@pytest.mark.parametrize("path", ENDPOINTS)
@pytest.mark.parametrize("header", ["valid", "wrong", "empty"])
def test_header_precedence_over_legacy_bearer(viper_client, path, header):
    client, _ = viper_client
    headers = {
        "X-Viper-Token": {"valid": VIPER_TOKEN, "wrong": WRONG_TOKEN, "empty": ""}[header],
        "Authorization": f"Bearer {VIPER_TOKEN if header != 'valid' else WRONG_TOKEN}",
    }
    response = client.post(path, headers=headers, json=ENDPOINTS[path])
    if header == "wrong":
        message = "Invalid token" if path == IMPORT_PATH else "Invalid Viper token"
        assert_envelope(response, 401, message=message)
    else:
        assert_envelope(response, 200)

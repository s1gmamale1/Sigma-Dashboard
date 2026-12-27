"""Locked W3 role/area contract; synthetic accounts and isolated DB only."""

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import permissions, ratelimit
from backend.app.config import Settings, get_settings
from backend.app.db import get_db
from backend.app.main import create_app
from backend.app.models import User
from backend.tests.conftest import COOKIE_PASSWORD, PASSWORD_HASH, assert_envelope, user_headers

# W4 adds `projects` between `people` and `administration`: admin and manager
# read+write, viewer read only (plan §4.1). Order matches `PLATFORM_AREAS`.
AREAS = ("home", "team", "performance", "people", "projects", "administration")
EXPECTED = {
    "admin": ((True, False), (True, True), (True, True), (True, True), (True, True), (True, True)),
    "manager": ((True, False), (True, True), (True, True), (True, True), (True, True), (False, False)),
    "viewer": ((True, False), (True, False), (True, False), (True, False), (True, False), (False, False)),
    "unknown": ((False, False),) * 6,
}


def expected_areas(role):
    return {area: {"read": read, "write": write} for area, (read, write) in zip(AREAS, EXPECTED[role])}


@pytest.fixture
def w3_env(db_engine):
    settings = Settings(
        _env_file=None, jwt_secret="synthetic-w3-jwt-signing-key-123456",
        viper_token="synthetic-w3-ingest-key", session_cookie_secure=False,
        sheet_sync_enabled=False, google_credentials_path=None,
        frontend_dist_path="/nonexistent-w3-frontend", hq_control_creds_path="",
    )
    application = create_app()
    with Session(db_engine) as db:
        db.add_all([
            User(username=role, display_name=role.title(), role=role, password_hash=PASSWORD_HASH)
            for role in ("admin", "manager", "viewer")
        ])
        db.commit()
        application.dependency_overrides[get_db] = lambda: db
        application.dependency_overrides[get_settings] = lambda: settings
        ratelimit.reset()
        client = TestClient(application)  # No lifespan: never initialize runtime DB.
        try:
            yield client, db, settings
        finally:
            client.close()
            application.dependency_overrides.clear()


@pytest.mark.parametrize("role", EXPECTED)
def test_exact_role_area_map(role):
    assert permissions.PLATFORM_AREAS == AREAS
    assert permissions.areas_for_role(role) == expected_areas(role)
    for area, access in expected_areas(role).items():
        assert permissions.can_access_area(role, area) is access["read"]
        assert permissions.can_access_area(role, area, write=True) is access["write"]
    # `projects` left this list in W4: it is now a real platform area (plan §4.1).
    for held in ("hq", "assistant", "ask_viper", "goals", "users", "missing"):
        assert permissions.can_access_area(role, held) is False
        assert permissions.can_access_area(role, held, write=True) is False


def test_area_payload_is_not_mutable_authority():
    result = permissions.areas_for_role("viewer")
    result["administration"]["read"] = True
    result["people"]["write"] = True
    assert permissions.areas_for_role("viewer") == expected_areas("viewer")


@pytest.mark.parametrize("role", ("admin", "manager", "viewer"))
def test_login_and_session_include_areas_alongside_legacy_permissions(w3_env, role):
    client, _, settings = w3_env
    login = client.post("/api/v1/platform/auth/login", json={"username": role, "password": COOKIE_PASSWORD})
    for response in (login, client.get("/api/v1/platform/auth/session")):
        data = assert_envelope(response, 200)["data"]
        assert data["role"] == role
        assert data["areas"] == expected_areas(role)
        assert data["permissions"] == permissions.permissions_for(role)
    client.cookies.clear()
    response = client.get("/api/v1/platform/auth/session", headers=user_headers(settings, role))
    assert assert_envelope(response, 200)["data"]["areas"] == expected_areas(role)


@pytest.mark.parametrize("role", ("admin", "manager", "viewer"))
@pytest.mark.parametrize("write", (False, True))
def test_require_area_dependency_enforces_map(w3_env, role, write):
    client, _, settings = w3_env
    for area in (*AREAS, "hq"):
        def probe(user: User = Depends(permissions.require_area(area, write=write))):
            return {"data": {"role": user.role}, "meta": {}, "error": None}

        path = f"/w3-test/{area}/{write}"
        client.app.get(path)(probe)
        allowed = expected_areas(role).get(area, {}).get("write" if write else "read", False)
        assert_envelope(
            client.get(path, headers=user_headers(settings, role)),
            200 if allowed else 404, message=None if allowed else "Not found",
        )


def test_existing_bearer_observes_role_change(w3_env):
    client, db, settings = w3_env
    headers = user_headers(settings, "admin")
    assert_envelope(client.get("/api/v1/platform/administration/overview", headers=headers), 200)
    db.scalar(select(User).where(User.username == "admin")).role = "viewer"
    db.commit()
    assert_envelope(client.get("/api/v1/platform/administration/overview", headers=headers), 404, message="Not found")

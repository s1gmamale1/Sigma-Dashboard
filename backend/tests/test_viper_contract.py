"""Pin Viper's public contract using real authentication and an isolated database."""

import pytest

from backend.tests.conftest import (
    ENDPOINTS,
    IMPORT_PATH,
    VIPER_TOKEN,
    WRONG_TOKEN,
    assert_envelope,
    cookie_login,
    COOKIE_PASSWORD,
)


def user_headers(client, role):
    """Use the real login so the JWT binds to this fixture's stored password hash."""
    response = client.post(
        "/api/v1/auth/login", json={"username": role, "password": COOKIE_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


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
        assert set(data) == DATA_KEYS[path]
        if path == IMPORT_PATH:
            assert data["status"] == "success"
            for field in ("started_at", "finished_at", "error_message"):
                assert type(data[field]) is str
    else:
        message = "Invalid Viper token"
        if path == IMPORT_PATH and auth == "missing":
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
        # No "input" (nor "ctx"/"url"): validation details must never echo the submitted
        # payload back to the caller — a malformed login would otherwise reflect passwords.
        assert set(error) == {"type", "loc", "msg"}


@pytest.mark.parametrize("role", ["admin", "manager", "viewer"])
@pytest.mark.parametrize("viper", [None, "wrong", "valid"])
def test_import_sheet_present_viper_header_decides_before_jwt(viper_client, role, viper):
    client, _ = viper_client
    headers = user_headers(client, role)
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    if viper is not None:
        headers["X-Viper-Token"] = VIPER_TOKEN if viper == "valid" else WRONG_TOKEN
    response = client.post(IMPORT_PATH, headers=headers)
    if viper == "wrong":
        assert_envelope(response, 401, message="Invalid Viper token")
    elif role == "viewer" and viper != "valid":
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
        assert_envelope(response, 401, message="Invalid Viper token")
    elif header == "empty":
        # W2 hardening: a present-but-empty X-Viper-Token is rejected (401) and never
        # falls through to the Authorization bearer token.
        assert_envelope(response, 401, message="Invalid Viper token")
    else:
        assert_envelope(response, 200)


# --------------------------------------------------------------------------- #
# Review follow-ups: data key sets (finding 5), cookie auth on import-sheet (finding 3).
# --------------------------------------------------------------------------- #

DATA_KEYS = {
    "/api/v1/viper/attendance": {
        "chase_state", "check_in_at", "check_out_at", "id", "minutes_late", "notes",
        "person", "shift_date", "status",
    },
    "/api/v1/viper/report": {"id"},
    "/api/v1/viper/evaluation": {
        "composite_score", "grade", "how", "id", "period_end", "period_start", "person",
        "updated_at", "what", "why",
    },
    "/api/v1/viper/feedback": {
        "created_at", "feedback_date", "grade_adjustment", "id", "note", "person", "source",
    },
    "/api/v1/viper/goal": {
        "deadline", "id", "last_update_at", "latest_log", "next_nudge_at", "owner",
        "progress_percent", "slug", "status", "title", "topic_id",
    },
    "/api/v1/viper/project-condition": {
        "active", "last_activity_at", "logs", "open_items", "summary", "title", "topic_id",
        "updated_at",
    },
    IMPORT_PATH: {"error_message", "finished_at", "id", "started_at", "status"},
}


def test_data_key_sets_are_pinned_for_every_endpoint():
    assert set(DATA_KEYS) == set(ENDPOINTS)


@pytest.mark.parametrize("role", ["admin", "manager"])
def test_import_sheet_accepts_cookie_session_with_csrf(viper_client, role):
    """Finding 3: a cookie session can trigger the dual-auth import, CSRF enforced."""
    client, _ = viper_client
    csrf = cookie_login(client, role)
    assert_envelope(client.post(IMPORT_PATH), 403, message="CSRF token missing or invalid")
    body = assert_envelope(client.post(IMPORT_PATH, headers={"X-CSRF-Token": csrf}), 200)
    assert set(body["data"]) == DATA_KEYS[IMPORT_PATH]


def test_import_sheet_cookie_session_viewer_is_read_only(viper_client):
    client, _ = viper_client
    csrf = cookie_login(client, "viewer")
    assert_envelope(
        client.post(IMPORT_PATH, headers={"X-CSRF-Token": csrf}), 403, message="This account is read-only",
    )


@pytest.mark.parametrize("csrf_sent", [False, True])
def test_import_sheet_wrong_viper_header_wins_over_cookie_session(viper_client, csrf_sent):
    """Finding 3 precedence: a presented wrong X-Viper-Token is refused even with a cookie session."""
    client, _ = viper_client
    csrf = cookie_login(client, "admin")
    headers = {"X-Viper-Token": WRONG_TOKEN}
    if csrf_sent:
        headers["X-CSRF-Token"] = csrf
    assert_envelope(client.post(IMPORT_PATH, headers=headers), 401, message="Invalid Viper token")


def test_import_sheet_valid_viper_header_with_cookie_session_needs_no_csrf(viper_client):
    client, _ = viper_client
    cookie_login(client, "admin")
    assert_envelope(client.post(IMPORT_PATH, headers={"X-Viper-Token": VIPER_TOKEN}), 200)

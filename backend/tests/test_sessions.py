"""Server-side session auth (ADR 0003): cookie-only login, revocation, CSRF.

Synthetic accounts only. The legacy bearer path is asserted unchanged alongside.
"""

import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app import ratelimit
from backend.app.auth import hash_password
from backend.app.config import Settings, get_settings
from backend.app.db import Base, get_db
from backend.app.main import app
from backend.app.models import Person, User

PASSWORD = "synthetic-password-1"


def make_settings(**overrides) -> Settings:
    values = {
        "jwt_secret": "unit-test-jwt-secret-0123456789",
        "viper_token": "unit-test-viper-token-0123456789",
        "session_cookie_secure": False,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = Session(engine)
    db.add_all(
        [
            User(username="syn-admin", display_name="Syn Admin", password_hash=hash_password(PASSWORD), role="admin"),
            User(username="syn-manager", display_name="Syn Manager", password_hash=hash_password(PASSWORD), role="manager"),
            User(username="syn-off", display_name="Syn Off", password_hash=hash_password(PASSWORD), role="viewer", active=False),
            User(username="syn-temp", display_name="Syn Temp", password_hash=hash_password(PASSWORD), role="viewer", must_change_password=True),
            Person(slug="syn-person", display_name="Syn Person", active=True, sort_order=1),
        ]
    )
    db.commit()
    settings = make_settings()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_settings] = lambda: settings
    ratelimit.reset()
    client = TestClient(app)
    yield client, db, settings
    db.close()


def login(client: TestClient, username: str = "syn-admin", password: str = PASSWORD):
    return client.post("/api/v1/platform/auth/login", json={"username": username, "password": password})


def csrf(resp) -> dict:
    return {"X-CSRF-Token": resp.json()["data"]["csrf_token"]}


def cookie_header(resp, name: str) -> str:
    for raw in resp.headers.get_list("set-cookie"):
        if raw.startswith(name + "="):
            return raw
    raise AssertionError(f"no {name} cookie in {resp.headers.get_list('set-cookie')}")


def test_session_login_sets_httponly_cookie_and_returns_no_token(env):
    client, _, _ = env
    resp = login(client)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"data", "meta", "error"}
    assert body["error"] is None
    assert "access_token" not in body["data"]
    assert body["data"]["username"] == "syn-admin"
    assert body["data"]["csrf_token"]
    session_cookie = cookie_header(resp, "sigma_session").lower()
    assert "httponly" in session_cookie
    assert "samesite=lax" in session_cookie
    assert "path=/" in session_cookie
    csrf_cookie = cookie_header(resp, "sigma_csrf").lower()
    assert "httponly" not in csrf_cookie


def test_session_cookie_secure_flag_default_on_and_configurable(env):
    client, _, _ = env
    app.dependency_overrides[get_settings] = lambda: make_settings(session_cookie_secure=True)
    assert "secure" in cookie_header(login(client), "sigma_session").lower()
    app.dependency_overrides[get_settings] = lambda: make_settings(session_cookie_samesite="strict")
    assert "samesite=strict" in cookie_header(login(client), "sigma_session").lower()


def test_session_login_rejects_bad_password_and_disabled_account(env):
    client, _, _ = env
    bad = login(client, password="wrong")
    assert bad.status_code == 401
    assert bad.json()["data"] is None
    assert bad.json()["error"]["code"] == "HTTP_ERROR"
    assert "sigma_session" not in bad.cookies
    off = login(client, username="syn-off")
    assert off.status_code == 401


def test_session_id_is_stored_hashed(env):
    from backend.app.models import AuthSession

    client, db, _ = env
    login(client)
    raw = client.cookies.get("sigma_session")
    rows = list(db.scalars(select(AuthSession)))
    assert len(rows) == 1
    assert rows[0].token_hash != raw
    assert raw not in rows[0].token_hash
    assert rows[0].expires_at is not None


def test_cookie_authenticates_session_and_legacy_read(env):
    client, _, _ = env
    login(client)
    me = client.get("/api/v1/platform/auth/session")
    assert me.status_code == 200
    assert me.json()["data"]["username"] == "syn-admin"
    legacy = client.get("/api/v1/auth/me")
    assert legacy.status_code == 200
    assert legacy.json()["data"]["username"] == "syn-admin"
    assert client.get("/api/v1/attendance/today").status_code == 200


def test_missing_or_unknown_cookie_is_401(env):
    client, _, _ = env
    assert client.get("/api/v1/platform/auth/session").status_code == 401
    client.cookies.set("sigma_session", "not-a-real-session")
    resp = client.get("/api/v1/platform/auth/session")
    assert resp.status_code == 401
    assert resp.json()["data"] is None


def test_logout_revokes_session_server_side(env):
    client, _, _ = env
    resp = login(client)
    raw = client.cookies.get("sigma_session")
    out = client.post("/api/v1/platform/auth/logout", headers=csrf(resp))
    assert out.status_code == 200, out.text
    client.cookies.set("sigma_session", raw)  # replay the revoked cookie
    assert client.get("/api/v1/platform/auth/session").status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 401


def test_expired_session_is_rejected(env):
    from datetime import timedelta

    from backend.app.db import utc_now
    from backend.app.models import AuthSession

    client, db, _ = env
    login(client)
    row = db.scalar(select(AuthSession))
    row.expires_at = utc_now() - timedelta(minutes=1)
    db.commit()
    assert client.get("/api/v1/platform/auth/session").status_code == 401


def test_session_rechecks_active_flag(env):
    client, db, _ = env
    login(client)
    user = db.scalar(select(User).where(User.username == "syn-admin"))
    user.active = False
    db.commit()
    resp = client.get("/api/v1/platform/auth/session")
    assert resp.status_code == 403
    assert resp.json()["error"]["message"] == "Account is disabled"


def test_csrf_required_on_cookie_authenticated_writes(env):
    client, _, _ = env
    resp = login(client, username="syn-manager")
    # Logout without / with wrong CSRF token is refused and the session survives.
    assert client.post("/api/v1/platform/auth/logout").status_code == 403
    assert client.post("/api/v1/platform/auth/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.get("/api/v1/platform/auth/session").status_code == 200
    # Legacy write route via cookie: CSRF enforced there too.
    created = client.post(
        "/api/v1/viper/attendance",
        headers={"X-Viper-Token": "unit-test-viper-token-0123456789"},
        json={"person": {"slug": "syn-person", "display_name": "Syn Person"}, "shift_date": "2026-06-01"},
    )
    assert created.status_code == 200, created.text
    record_id = created.json()["data"]["id"]
    path = f"/api/v1/attendance/{record_id}/chase-state"
    refused = client.patch(path, json={"chase_state": "needs_chase"})
    assert refused.status_code == 403
    ok = client.patch(path, json={"chase_state": "needs_chase"}, headers=csrf(resp))
    assert ok.status_code == 200, ok.text


def test_csrf_not_required_for_bearer_writes(env):
    client, _, _ = env
    legacy = client.post("/api/v1/auth/login", json={"username": "syn-manager", "password": PASSWORD})
    token = legacy.json()["data"]["access_token"]
    login(client, username="syn-manager")  # cookie also present; bearer decides
    created = client.post(
        "/api/v1/viper/attendance",
        headers={"X-Viper-Token": "unit-test-viper-token-0123456789"},
        json={"person": {"slug": "syn-person", "display_name": "Syn Person"}, "shift_date": "2026-06-02"},
    )
    record_id = created.json()["data"]["id"]
    resp = client.patch(
        f"/api/v1/attendance/{record_id}/chase-state",
        json={"chase_state": "chased"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text


def test_legacy_bearer_login_unchanged(env):
    client, _, _ = env
    resp = client.post("/api/v1/auth/login", json={"username": "syn-admin", "password": PASSWORD})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert set(data) == {"access_token", "token_type", "expires_at", "username", "display_name", "role", "must_change_password"}
    assert "sigma_session" not in resp.cookies
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {data['access_token']}"})
    assert me.status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_temp_password_gate_applies_to_sessions(env):
    client, _, _ = env
    resp = login(client, username="syn-temp")
    assert resp.status_code == 200
    assert resp.json()["data"]["must_change_password"] is True
    gated = client.get("/api/v1/attendance/today")
    assert gated.status_code == 403
    assert "PASSWORD_CHANGE_REQUIRED" in gated.json()["error"]["message"]
    assert client.get("/api/v1/auth/me").status_code == 200


def test_session_login_is_rate_limited(env):
    client, _, _ = env
    for _ in range(5):
        assert login(client, password="wrong").status_code == 401
    assert login(client, password="wrong").status_code == 429


# --------------------------------------------------------------------------- #
# W2 hardening: the failure budget is spent by failures only, and the window
# state is pruned so it cannot grow without bound.
# --------------------------------------------------------------------------- #


def test_valid_logins_never_consume_the_rate_limit_budget(env):
    """A busy user signing in repeatedly must never be locked out of their own account."""
    client, _, _ = env
    for attempt in range(12):
        client.cookies.clear()
        resp = login(client)
        assert resp.status_code == 200, (attempt, resp.status_code, resp.text)
    # The budget is still untouched: five failures are needed before the 429.
    for _ in range(5):
        assert login(client, password="wrong").status_code == 401
    assert login(client, password="wrong").status_code == 429


def test_rate_limit_block_applies_to_valid_credentials_too(env):
    """Once the window budget is gone, the lockout holds even for the right password."""
    client, _, _ = env
    for _ in range(5):
        assert login(client, password="wrong").status_code == 401
    assert login(client).status_code == 429


class _FakeClock:
    """Stand-in for the `time` module inside ratelimit, with a hand-cranked monotonic."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now


def test_rate_limit_prunes_expired_entries_and_empty_keys(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(ratelimit, "time", clock)
    ratelimit.reset()
    try:
        for _ in range(ratelimit.MAX_ATTEMPTS):
            ratelimit.record_failure("198.51.100.1")
        assert ratelimit.allow("198.51.100.1") is False
        assert set(ratelimit._failures) == {"198.51.100.1"}

        # Past the window the stale timestamps — and the now-empty client key — are gone,
        # so a long-lived process does not accumulate one deque per IP ever seen.
        clock.now += ratelimit.WINDOW_SECONDS + 1
        assert ratelimit.allow("198.51.100.1") is True
        assert ratelimit._failures == {}

        # A failure from an unrelated client also sweeps other clients' expired keys.
        ratelimit.record_failure("198.51.100.2")
        clock.now += ratelimit.WINDOW_SECONDS + 1
        ratelimit.record_failure("198.51.100.3")
        assert set(ratelimit._failures) == {"198.51.100.3"}
    finally:
        ratelimit.reset()


# --------------------------------------------------------------------------- #
# W2 hardening: 422 bodies must never echo what was submitted.
# --------------------------------------------------------------------------- #

SENTINEL_SECRET = "synthetic-sentinel-secret-9f3a2b"


def test_validation_error_never_echoes_submitted_input(env):
    client, _, _ = env
    resp = client.post(
        "/api/v1/platform/auth/login",
        json={"password": SENTINEL_SECRET, "passphrase": SENTINEL_SECRET},
    )
    assert resp.status_code == 422, resp.text
    assert SENTINEL_SECRET not in resp.text
    body = resp.json()
    assert set(body) == {"data", "meta", "error"}
    assert body["data"] is None
    assert body["error"]["code"] == "VALIDATION_ERROR"
    errors = body["error"]["details"]["errors"]
    assert type(errors) is list and errors
    for error in errors:
        assert set(error) == {"type", "loc", "msg"}

# --------------------------------------------------------------------------- #
# Review fixes: sessions must not outlive their user; unusable Authorization
# headers must not fall back to the cookie.
# --------------------------------------------------------------------------- #


def admin_bearer(client: TestClient) -> dict:
    resp = client.post("/api/v1/auth/login", json={"username": "syn-admin", "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}


def test_deleted_users_sessions_do_not_resolve_to_reused_user_id(env):
    from backend.app.models import AuthSession

    client, db, _ = env
    headers = admin_bearer(client)
    victim = db.scalar(select(User).where(User.username == "syn-manager"))
    victim_id = victim.id
    resp = login(client, username="syn-manager")
    assert resp.status_code == 200
    raw = client.cookies.get("sigma_session")
    client.cookies.clear()

    deleted = client.delete(f"/api/v1/users/{victim_id}", headers=headers)
    assert deleted.status_code == 200, deleted.text
    db.expire_all()
    assert db.scalars(select(AuthSession).where(AuthSession.user_id == victim_id)).all() == []

    # Simulate SQLite reusing the freed rowid for a new account.
    db.add(
        User(
            id=victim_id,
            username="syn-replacement",
            display_name="Syn Replacement",
            password_hash=hash_password(PASSWORD),
            role="admin",
        )
    )
    db.commit()
    client.cookies.set("sigma_session", raw)
    replay = client.get("/api/v1/platform/auth/session")
    assert replay.status_code == 401, replay.text
    assert client.get("/api/v1/auth/me").status_code == 401


def test_user_delete_works_with_sqlite_foreign_keys_enforced():
    from sqlalchemy import event, text

    from backend.app.models import AuthSession

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    db = Session(engine)
    assert db.execute(text("PRAGMA foreign_keys")).scalar() == 1
    db.add_all(
        [
            User(username="syn-admin", display_name="Syn Admin", password_hash=hash_password(PASSWORD), role="admin"),
            User(username="syn-manager", display_name="Syn Manager", password_hash=hash_password(PASSWORD), role="manager"),
        ]
    )
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_settings] = lambda: make_settings()
    ratelimit.reset()
    try:
        client = TestClient(app, raise_server_exceptions=False)
        headers = admin_bearer(client)
        victim = db.scalar(select(User).where(User.username == "syn-manager"))
        victim_id = victim.id
        assert login(client, username="syn-manager").status_code == 200
        client.cookies.clear()
        deleted = client.delete(f"/api/v1/users/{victim_id}", headers=headers)
        assert deleted.status_code == 200, deleted.text
        db.expire_all()
        assert db.get(User, victim_id) is None
        assert db.scalars(select(AuthSession).where(AuthSession.user_id == victim_id)).all() == []
    finally:
        db.close()


def test_auth_sessions_fk_declares_ondelete_cascade():
    from backend.app.models import AuthSession

    fks = list(AuthSession.__table__.c.user_id.foreign_keys)
    assert len(fks) == 1
    assert (fks[0].ondelete or "").upper() == "CASCADE"


# --------------------------------------------------------------------------- #
# W2 hardening: a password change or admin reset kills every session that was
# issued against the old password.
# --------------------------------------------------------------------------- #

NEW_PASSWORD = "synthetic-password-2"


def _assert_session_dead(client: TestClient, raw: str) -> None:
    client.cookies.clear()
    client.cookies.set("sigma_session", raw)
    assert client.get("/api/v1/platform/auth/session").status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/attendance/today").status_code == 401


def test_self_password_change_revokes_every_session(env):
    from backend.app.models import AuthSession

    client, db, _ = env
    login(client, username="syn-manager")
    stale = client.cookies.get("sigma_session")
    client.cookies.clear()
    current_login = login(client, username="syn-manager")
    current = client.cookies.get("sigma_session")

    changed = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=csrf(current_login),
    )
    assert changed.status_code == 200, changed.text

    db.expire_all()
    user = db.scalar(select(User).where(User.username == "syn-manager"))
    rows = list(db.scalars(select(AuthSession).where(AuthSession.user_id == user.id)))
    assert len(rows) == 2
    assert all(row.revoked_at is not None for row in rows)
    for raw in (stale, current):
        _assert_session_dead(client, raw)

    # The new password still works and issues a usable session.
    client.cookies.clear()
    assert login(client, username="syn-manager", password=NEW_PASSWORD).status_code == 200
    assert client.get("/api/v1/platform/auth/session").status_code == 200


def test_self_password_change_leaves_other_users_sessions_alone(env):
    client, db, _ = env
    login(client, username="syn-admin")
    admin_raw = client.cookies.get("sigma_session")
    client.cookies.clear()
    manager_login = login(client, username="syn-manager")
    changed = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=csrf(manager_login),
    )
    assert changed.status_code == 200, changed.text
    client.cookies.clear()
    client.cookies.set("sigma_session", admin_raw)
    me = client.get("/api/v1/platform/auth/session")
    assert me.status_code == 200
    assert me.json()["data"]["username"] == "syn-admin"


def test_failed_self_password_change_keeps_sessions_alive(env):
    client, _, _ = env
    resp = login(client, username="syn-manager")
    raw = client.cookies.get("sigma_session")
    refused = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "wrong", "new_password": NEW_PASSWORD},
        headers=csrf(resp),
    )
    assert refused.status_code == 400
    client.cookies.clear()
    client.cookies.set("sigma_session", raw)
    assert client.get("/api/v1/platform/auth/session").status_code == 200


def test_admin_password_reset_revokes_every_session_of_that_user(env):
    from backend.app.models import AuthSession

    client, db, _ = env
    victim_id = db.scalar(select(User).where(User.username == "syn-manager")).id
    login(client, username="syn-manager")
    stale = client.cookies.get("sigma_session")
    client.cookies.clear()
    login(client, username="syn-manager")
    other = client.cookies.get("sigma_session")
    client.cookies.clear()

    headers = admin_bearer(client)
    reset = client.post(
        f"/api/v1/users/{victim_id}/reset-password",
        json={"temp_password": NEW_PASSWORD},
        headers=headers,
    )
    assert reset.status_code == 200, reset.text

    db.expire_all()
    rows = list(db.scalars(select(AuthSession).where(AuthSession.user_id == victim_id)))
    assert len(rows) == 2
    assert all(row.revoked_at is not None for row in rows)
    for raw in (stale, other):
        _assert_session_dead(client, raw)


def test_admin_password_reset_does_not_revoke_the_admins_own_session(env):
    client, db, _ = env
    victim_id = db.scalar(select(User).where(User.username == "syn-manager")).id
    admin_login = login(client, username="syn-admin")
    admin_raw = client.cookies.get("sigma_session")
    reset = client.post(
        f"/api/v1/users/{victim_id}/reset-password",
        json={"temp_password": NEW_PASSWORD},
        headers=csrf(admin_login),
    )
    assert reset.status_code == 200, reset.text
    client.cookies.clear()
    client.cookies.set("sigma_session", admin_raw)
    assert client.get("/api/v1/platform/auth/session").status_code == 200


UNUSABLE_AUTH = ["", "Bearer", "Bearer ", "Basic x"]


async def _call_with_raw_authorization(path: str, method: str, raw_auth: str, cookies: dict, headers: dict):
    """Send an Authorization header exactly as given (including empty) over ASGI."""
    import httpx

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", cookies=cookies) as ac:
        hdrs = [(b"authorization", raw_auth.encode("latin-1"))] + [
            (k.lower().encode(), v.encode()) for k, v in headers.items()
        ]
        return await ac.request(method, path, headers=hdrs)


def raw_call(path: str, method: str, raw_auth: str, cookies: dict, headers: dict | None = None):
    import asyncio

    return asyncio.run(_call_with_raw_authorization(path, method, raw_auth, cookies, headers or {}))


@pytest.mark.parametrize("raw_auth", UNUSABLE_AUTH)
def test_unusable_authorization_header_does_not_fall_back_to_cookie(env, raw_auth):
    client, _, _ = env
    assert login(client).status_code == 200
    raw = client.cookies.get("sigma_session")
    resp = raw_call("/api/v1/platform/auth/session", "GET", raw_auth, {"sigma_session": raw})
    assert resp.status_code == 401, (raw_auth, resp.status_code, resp.text)
    legacy = raw_call("/api/v1/auth/me", "GET", raw_auth, {"sigma_session": raw})
    assert legacy.status_code == 401, (raw_auth, legacy.status_code, legacy.text)


@pytest.mark.parametrize("raw_auth", UNUSABLE_AUTH)
def test_logout_with_unusable_authorization_header_is_rejected(env, raw_auth):
    client, _, _ = env
    resp = login(client)
    raw = client.cookies.get("sigma_session")
    token = resp.json()["data"]["csrf_token"]
    out = raw_call(
        "/api/v1/platform/auth/logout", "POST", raw_auth, {"sigma_session": raw}, {"X-CSRF-Token": token}
    )
    assert out.status_code == 401, (raw_auth, out.status_code, out.text)
    # Rejected logout must not pretend to sign out: the session is untouched and still revocable.
    client.cookies.clear()
    client.cookies.set("sigma_session", raw)
    assert client.get("/api/v1/platform/auth/session").status_code == 200
    ok_out = client.post("/api/v1/platform/auth/logout", headers={"X-CSRF-Token": token})
    assert ok_out.status_code == 200
    client.cookies.clear()
    client.cookies.set("sigma_session", raw)
    assert client.get("/api/v1/platform/auth/session").status_code == 401


def test_logout_revokes_cookie_session_even_when_cookie_authenticated(env):
    client, _, _ = env
    resp = login(client)
    raw = client.cookies.get("sigma_session")
    out = client.post("/api/v1/platform/auth/logout", headers=csrf(resp))
    assert out.status_code == 200
    client.cookies.clear()
    client.cookies.set("sigma_session", raw)
    assert client.get("/api/v1/platform/auth/session").status_code == 401


def test_bearer_logout_does_not_revoke_unrelated_cookie_session(env):
    client, _, _ = env
    login(client, username="syn-manager")
    raw = client.cookies.get("sigma_session")
    headers = admin_bearer(client)
    out = client.post("/api/v1/platform/auth/logout", headers=headers)
    assert out.status_code == 200, out.text
    client.cookies.clear()
    client.cookies.set("sigma_session", raw)
    me = client.get("/api/v1/platform/auth/session")
    assert me.status_code == 200
    assert me.json()["data"]["username"] == "syn-manager"


def test_platform_auth_responses_are_never_cached(env):
    client, _, _ = env
    bad = login(client, password="wrong")
    assert "no-store" in bad.headers.get("cache-control", "")
    resp = login(client)
    assert "no-store" in resp.headers.get("cache-control", "")
    me = client.get("/api/v1/platform/auth/session")
    assert "no-store" in me.headers.get("cache-control", "")
    out = client.post("/api/v1/platform/auth/logout", headers=csrf(resp))
    assert "no-store" in out.headers.get("cache-control", "")
    anon = client.get("/api/v1/platform/auth/session")
    assert anon.status_code == 401
    assert "no-store" in anon.headers.get("cache-control", "")


def test_login_runs_bcrypt_for_unknown_and_disabled_users(env, monkeypatch):
    """Unknown or disabled usernames must cost one bcrypt check, like a wrong password."""
    from backend.app.platform import routes as platform_routes

    calls = []
    real = platform_routes.check_password

    def counting(password, password_hash):
        calls.append(password_hash)
        return real(password, password_hash)

    monkeypatch.setattr(platform_routes, "check_password", counting)
    client, _, _ = env
    for username in ("no-such-user", "syn-off", "syn-admin"):
        calls.clear()
        login(client, username=username, password="wrong")
        assert len(calls) == 1, username
        assert calls[0].startswith("$2"), username


# Unsafe routes that are deliberately reachable without a session/CSRF.
_PUBLIC_WRITES = {
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/platform/auth/login"),
}


def _unsafe_routes():
    from fastapi.routing import APIRoute

    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods & {"POST", "PUT", "PATCH", "DELETE"}):
            if (method, route.path) not in _PUBLIC_WRITES:
                yield method, route.path


def _concrete(path: str) -> str:
    import re

    return re.sub(r"\{[^}]+\}", "syn-probe", path)


def test_unsafe_route_sweep_is_not_empty():
    routes = list(_unsafe_routes())
    assert len(routes) > 10
    assert any(p.startswith("/api/v1/hq") for _, p in routes)
    assert any("/assistant/" in p for _, p in routes)


@pytest.mark.parametrize("method,path", list(_unsafe_routes()))
def test_every_write_refuses_no_credentials_and_cookie_without_csrf(env, method, path):
    client, _, _ = env
    url = _concrete(path)
    anon = client.request(method, url, json={})
    assert anon.status_code in (401, 403), (method, path, anon.status_code, anon.text[:200])

    login(client)  # admin cookie session, deliberately no X-CSRF-Token below
    no_csrf = client.request(method, url, json={})
    if path.startswith("/api/v1/viper/"):
        # Viper ingest is token-only: a user cookie grants nothing there, CSRF or not.
        assert no_csrf.status_code == 401, (method, path, no_csrf.status_code, no_csrf.text[:200])
        return
    assert no_csrf.status_code == 403, (method, path, no_csrf.status_code, no_csrf.text[:200])
    assert "CSRF" in no_csrf.text, (method, path, no_csrf.text[:200])


# --------------------------------------------------------------------------- #
# Review fix (Important): login admission must *reserve* the failure slot under
# the lock before authentication runs. Checking the budget and charging the
# failure afterwards admits every concurrent attempt in the same instant.
# --------------------------------------------------------------------------- #

CONCURRENT_ATTEMPTS = 18
RACE_CLIENT = "198.51.100.7"


def _run_concurrently(work, count: int) -> list:
    """Run `work()` on `count` threads released together; return their results."""
    barrier = threading.Barrier(count)
    results: list = []
    guard = threading.Lock()

    def runner() -> None:
        barrier.wait()
        outcome = work()
        with guard:
            results.append(outcome)

    threads = [threading.Thread(target=runner) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == count
    return results


def test_reserve_admits_at_most_the_budget_under_concurrency():
    """Concurrent reservations for one client share one budget, not one budget each."""
    ratelimit.reset()
    try:
        tokens = _run_concurrently(lambda: ratelimit.reserve(RACE_CLIENT), CONCURRENT_ATTEMPTS)
        granted = [token for token in tokens if token is not None]
        assert len(granted) == ratelimit.MAX_ATTEMPTS
        assert len(set(granted)) == ratelimit.MAX_ATTEMPTS  # tokens are unique, so refunds cannot alias
        assert ratelimit.reserve(RACE_CLIENT) is None
    finally:
        ratelimit.reset()


@pytest.fixture
def threaded_env(tmp_path):
    """Login client with a *per-request* DB session, so threads never share a Session."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'threaded.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    with Session(engine) as seed:
        seed.add(
            User(
                username="syn-admin",
                display_name="Syn Admin",
                password_hash=hash_password(PASSWORD),
                role="admin",
            )
        )
        seed.commit()

    def per_request_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = per_request_db
    app.dependency_overrides[get_settings] = lambda: make_settings()
    ratelimit.reset()
    client = TestClient(app)
    try:
        yield client
    finally:
        client.close()
        engine.dispose()


def test_concurrent_failed_logins_cannot_exceed_the_failure_budget(threaded_env):
    """15-20 simultaneous wrong-password logins for one client: 5 reach auth, the rest are 429."""
    client = threaded_env
    codes = _run_concurrently(lambda: login(client, password="wrong").status_code, CONCURRENT_ATTEMPTS)
    assert set(codes) == {401, 429}, codes
    assert codes.count(401) == ratelimit.MAX_ATTEMPTS, codes
    assert codes.count(429) == CONCURRENT_ATTEMPTS - ratelimit.MAX_ATTEMPTS, codes
    # The budget is spent, so even the right password is refused for the rest of the window.
    assert login(client).status_code == 429


def test_valid_logins_refund_their_reservation_and_leave_no_state(threaded_env):
    """A correct password refunds its slot, so a busy user is never locked out of their account."""
    client = threaded_env
    for attempt in range(ratelimit.MAX_ATTEMPTS * 3):
        client.cookies.clear()
        resp = login(client)
        assert resp.status_code == 200, (attempt, resp.status_code, resp.text)
    assert ratelimit._failures == {}  # every reservation refunded, and the emptied key dropped


def test_reserve_and_release_prune_expired_entries_and_empty_keys(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(ratelimit, "time", clock)
    ratelimit.reset()
    try:
        tokens = [ratelimit.reserve("198.51.100.4") for _ in range(ratelimit.MAX_ATTEMPTS)]
        assert all(token is not None for token in tokens)
        assert ratelimit.reserve("198.51.100.4") is None
        assert set(ratelimit._failures) == {"198.51.100.4"}

        # A refund frees exactly one slot, and nothing else.
        ratelimit.release("198.51.100.4", tokens[-1])
        assert len(ratelimit._failures["198.51.100.4"]) == ratelimit.MAX_ATTEMPTS - 1
        assert ratelimit.reserve("198.51.100.4") is not None
        assert ratelimit.reserve("198.51.100.4") is None

        # A refund that empties a key drops the key.
        ratelimit.reset()
        solo = ratelimit.reserve("198.51.100.5")
        ratelimit.release("198.51.100.5", solo)
        assert ratelimit._failures == {}

        # Expired reservations fall out of the window, and emptied keys are swept by any call.
        ratelimit.reserve("198.51.100.6")
        clock.now += ratelimit.WINDOW_SECONDS + 1
        assert ratelimit.reserve("198.51.100.6") is not None
        assert len(ratelimit._failures["198.51.100.6"]) == 1
        clock.now += ratelimit.WINDOW_SECONDS + 1
        ratelimit.reserve(RACE_CLIENT)
        assert set(ratelimit._failures) == {RACE_CLIENT}

        # Releasing a token that already expired out of the window is a harmless no-op.
        ratelimit.release("198.51.100.6", 10**9)
        assert set(ratelimit._failures) == {RACE_CLIENT}
    finally:
        ratelimit.reset()


# --------------------------------------------------------------------------- #
# Review fix (Important): a login that verified the *old* password must not
# issue a session when a reset/change/deactivation commits while bcrypt is in
# flight. The guard is a conditional UPDATE on the user row, checked by rowcount.
# --------------------------------------------------------------------------- #


@pytest.fixture
def race_env(tmp_path):
    """Request session plus a second, independent session on one file database."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'race.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    db = Session(engine)
    db.add_all(
        [
            User(username="syn-admin", display_name="Syn Admin", password_hash=hash_password(PASSWORD), role="admin"),
            User(username="syn-manager", display_name="Syn Manager", password_hash=hash_password(PASSWORD), role="manager"),
        ]
    )
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_settings] = lambda: make_settings()
    ratelimit.reset()
    client = TestClient(app)
    try:
        yield client, db, engine
    finally:
        client.close()
        db.close()
        engine.dispose()


def _commit_password_reset(engine, username: str) -> None:
    """An admin-style reset committed from another session: new hash + session revocation."""
    from backend.app.platform.sessions import revoke_user_sessions

    with Session(engine) as other:
        victim = other.scalar(select(User).where(User.username == username))
        victim.password_hash = hash_password(NEW_PASSWORD)
        revoke_user_sessions(other, victim.id)
        other.commit()


def _commit_deactivation(engine, username: str) -> None:
    with Session(engine) as other:
        victim = other.scalar(select(User).where(User.username == username))
        victim.active = False
        other.commit()


def _hook_once_after_password_check(monkeypatch, module, hook) -> list:
    """Run `hook()` exactly once, the moment a password check first returns True."""
    real = module.check_password
    fired: list[bool] = []

    def racing(password: str, password_hash: str) -> bool:
        okay = real(password, password_hash)
        if okay and not fired:
            fired.append(True)
            hook()  # the reset/change lands here, between the check and issue_session()
        return okay

    monkeypatch.setattr(module, "check_password", racing)
    return fired


def test_in_flight_platform_login_is_refused_when_the_password_is_reset(race_env, monkeypatch):
    from backend.app.models import AuthSession
    from backend.app.platform import routes as platform_routes

    client, db, engine = race_env
    fired = _hook_once_after_password_check(
        monkeypatch, platform_routes, lambda: _commit_password_reset(engine, "syn-manager")
    )
    resp = login(client, username="syn-manager")
    assert fired == [True]  # the race really happened
    assert resp.status_code == 401, resp.text
    assert resp.json()["data"] is None
    assert resp.json()["error"]["message"] == "Invalid username or password"
    assert resp.headers.get_list("set-cookie") == []
    db.expire_all()
    assert list(db.scalars(select(AuthSession))) == []  # no session was issued

    # The old password is now simply wrong, and the new one logs in normally.
    client.cookies.clear()
    assert login(client, username="syn-manager").status_code == 401
    client.cookies.clear()
    assert login(client, username="syn-manager", password=NEW_PASSWORD).status_code == 200


def test_in_flight_platform_login_is_refused_when_the_account_is_disabled(race_env, monkeypatch):
    from backend.app.models import AuthSession
    from backend.app.platform import routes as platform_routes

    client, db, engine = race_env
    fired = _hook_once_after_password_check(
        monkeypatch, platform_routes, lambda: _commit_deactivation(engine, "syn-manager")
    )
    resp = login(client, username="syn-manager")
    assert fired == [True]
    assert resp.status_code == 401, resp.text
    assert resp.headers.get_list("set-cookie") == []
    db.expire_all()
    assert list(db.scalars(select(AuthSession))) == []


def test_in_flight_bearer_login_is_refused_when_the_password_is_reset(race_env, monkeypatch):
    from backend.app import routes as legacy_routes

    client, _, engine = race_env
    fired = _hook_once_after_password_check(
        monkeypatch, legacy_routes, lambda: _commit_password_reset(engine, "syn-manager")
    )
    resp = client.post("/api/v1/auth/login", json={"username": "syn-manager", "password": PASSWORD})
    assert fired == [True]
    assert resp.status_code == 401, resp.text
    assert resp.json()["data"] is None
    assert resp.json()["error"]["message"] == "Invalid username or password"

    # The new password still mints a token, so the guard did not break the happy path.
    good = client.post("/api/v1/auth/login", json={"username": "syn-manager", "password": NEW_PASSWORD})
    assert good.status_code == 200, good.text
    assert good.json()["data"]["access_token"]


def test_in_flight_login_does_not_refund_its_rate_limit_slot(race_env, monkeypatch):
    """A 401 from the conditional UPDATE is a failed login: its reservation stays spent."""
    from backend.app.platform import routes as platform_routes

    client, _, engine = race_env
    _hook_once_after_password_check(
        monkeypatch, platform_routes, lambda: _commit_password_reset(engine, "syn-manager")
    )
    assert login(client, username="syn-manager").status_code == 401
    assert sum(len(window) for window in ratelimit._failures.values()) == 1

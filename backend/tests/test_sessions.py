"""Server-side session auth (ADR 0003): cookie-only login, revocation, CSRF.

Synthetic accounts only. The legacy bearer path is asserted unchanged alongside.

Runs on in-memory SQLite by default and, with ``SIGMA_TEST_PG_URL`` set, on a
throwaway PostgreSQL database migrated by ``alembic upgrade head`` — the schema
production actually gets. The engine comes from the `db_engine` fixture in
conftest; nothing else in this file is dialect-aware except
``test_user_delete_works_with_sqlite_foreign_keys_enforced``, which is about a
SQLite pragma and so builds its own SQLite engine on either run.
"""

import os
import re
import threading
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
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


def production_sessionmaker(engine) -> sessionmaker:
    """A session factory configured exactly like `backend/app/db.py:SessionLocal`.

    `autoflush=False` is the setting that matters for the ordering tests below: with
    autoflush on, any `db.execute()` first flushes the pending ORM writes, which hides
    a handler that revokes sessions before it has written the new password. Production
    has it off, so tests that assert statement order must have it off too.
    """
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


@pytest.fixture
def env(db_engine):
    """Synthetic accounts on an empty database.

    `db_engine` (conftest) decides which database that is: in-memory SQLite by
    default, the session's throwaway PostgreSQL database when
    ``SIGMA_TEST_PG_URL`` is set. Every route and helper reaches the same
    session through `get_db` — the app's only consumer of `SessionLocal`, which
    `db_engine` repoints as well — so wiring the engine in here is enough to
    move the whole file onto PostgreSQL.
    """
    __tracebackhide__ = True
    db = Session(db_engine)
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
        assert set(ratelimit.snapshot()) == {"198.51.100.1"}

        # Past the window the stale timestamps — and the now-empty client key — are gone,
        # so a long-lived process does not accumulate one window per IP ever seen.
        clock.now += ratelimit.WINDOW_SECONDS + 1
        assert ratelimit.allow("198.51.100.1") is True
        assert ratelimit.snapshot() == {}

        # A failure from an unrelated client also sweeps other clients' expired keys.
        ratelimit.record_failure("198.51.100.2")
        clock.now += ratelimit.WINDOW_SECONDS + 1
        ratelimit.record_failure("198.51.100.3")
        assert set(ratelimit.snapshot()) == {"198.51.100.3"}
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

    # Re-create the account under the freed id: SQLite hands out a recycled
    # rowid on its own, and on PostgreSQL the explicit id stages the same
    # collision deliberately.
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


# --------------------------------------------------------------------------- #
# Review fix (Important): the *statement order* of the password write and the
# session revocation inside one transaction.
#
# Production's `SessionLocal` has `autoflush=False` (backend/app/db.py), so
# `user.password_hash = ...` sits in the unit of work until something flushes it,
# and the Core UPDATE inside `revoke_user_sessions()` does **not** flush it. Without
# an explicit `db.flush()` the revocation therefore reaches the server first and
# `UPDATE users` only lands at commit.
#
# That order matters because an in-flight login's `claim_login()` takes the write
# lock on `users.id` and then writes `auth_sessions`. On PostgreSQL, row locks are
# taken per statement, so a writer that locks `auth_sessions` first and `users`
# last can interleave with a login that locked `users` first — the two transactions
# no longer serialize on one row in a consistent order. Locking `users.id` first,
# always, is what makes `claim_login()`'s guard airtight.
# --------------------------------------------------------------------------- #

PASSWORD_WRITE = ("users", "password_hash")
REVOKE_WRITE = ("auth_sessions", "revoked_at")
PG_URL_ENV = "SIGMA_TEST_PG_URL"


def _set_clause(statement: str) -> str:
    """The `SET ...` head of an UPDATE: whitespace collapsed, WHERE dropped, `=` tightened."""
    collapsed = " ".join(statement.split())
    head = re.split(r"\sWHERE\s", collapsed, maxsplit=1, flags=re.IGNORECASE)[0]
    return re.sub(r"\s*=\s*", "=", head)


def _index_of_update(statements: list[str], table: str, column: str) -> int:
    """Position of the first traced statement that UPDATEs `table`, assigning `column`."""
    for index, statement in enumerate(statements):
        clause = _set_clause(statement)
        if re.match(rf"UPDATE {table} SET\b", clause, re.IGNORECASE) and f"{column}=" in clause:
            return index
    return -1


def _trace_statements(engine) -> list[str]:
    """Record every statement `engine` sends to the server, in execution order."""
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements


def _psycopg_url(url: str) -> str:
    """This repo ships psycopg 3, so a bare `postgresql://` needs the driver spelled out."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


@contextmanager
def _throwaway_pg_engine(prefix: str):
    """A PostgreSQL database of its own, schema loaded, dropped again on exit.

    Skips the test when `SIGMA_TEST_PG_URL` is unset. Follows the maintenance-connection
    convention of test_alembic_baseline.py: the URL names a database that is only ever
    connected *through*, never dropped, and each test gets `<prefix>_<random>`.
    """
    maintenance = os.environ.get(PG_URL_ENV)
    if not maintenance:
        pytest.skip(f"{PG_URL_ENV} is not set; PostgreSQL row-locking check skipped")

    import uuid

    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    url = make_url(_psycopg_url(maintenance))
    name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(url.set(database=name))
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def ordered_engine(request, tmp_path):
    """One engine per backend: SQLite always, plus a throwaway PostgreSQL database
    when `SIGMA_TEST_PG_URL` names a server. Statement order is what production's row
    locking depends on, so PostgreSQL is the run that counts; the SQLite run keeps the
    assertion live in the default, dependency-free test run."""
    if request.param == "sqlite":
        engine = create_engine(
            f"sqlite:///{tmp_path / 'order.db'}", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(engine)
        try:
            yield engine
        finally:
            engine.dispose()
        return

    with _throwaway_pg_engine("sigma_order_test") as engine:
        yield engine


@pytest.fixture
def traced_env(ordered_engine):
    """A login client on `ordered_engine`, using production session settings, plus the
    ordered list of statements the engine executed."""
    db = production_sessionmaker(ordered_engine)()
    db.add_all(
        [
            User(username="syn-admin", display_name="Syn Admin", password_hash=hash_password(PASSWORD), role="admin"),
            User(username="syn-manager", display_name="Syn Manager", password_hash=hash_password(PASSWORD), role="manager"),
        ]
    )
    db.commit()
    statements = _trace_statements(ordered_engine)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_settings] = lambda: make_settings()
    ratelimit.reset()
    client = TestClient(app)
    try:
        yield client, db, statements
    finally:
        client.close()
        db.close()


def test_change_password_updates_users_before_auth_sessions(traced_env):
    client, db, statements = traced_env
    assert db.autoflush is False  # the production setting this test exists for
    session_login = login(client, username="syn-manager")
    assert session_login.status_code == 200, session_login.text
    statements.clear()  # trace the change-password request only

    changed = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=csrf(session_login),
    )
    assert changed.status_code == 200, changed.text

    password_at = _index_of_update(statements, *PASSWORD_WRITE)
    revoke_at = _index_of_update(statements, *REVOKE_WRITE)
    assert password_at >= 0, statements
    assert revoke_at >= 0, statements
    assert password_at < revoke_at, [statements[password_at], statements[revoke_at]]


def test_admin_reset_updates_users_before_auth_sessions(traced_env):
    client, db, statements = traced_env
    assert db.autoflush is False
    victim_id = db.scalar(select(User).where(User.username == "syn-manager")).id
    assert login(client, username="syn-manager").status_code == 200
    client.cookies.clear()
    headers = admin_bearer(client)
    statements.clear()  # trace the reset-password request only

    reset = client.post(
        f"/api/v1/users/{victim_id}/reset-password",
        json={"temp_password": NEW_PASSWORD},
        headers=headers,
    )
    assert reset.status_code == 200, reset.text

    password_at = _index_of_update(statements, *PASSWORD_WRITE)
    revoke_at = _index_of_update(statements, *REVOKE_WRITE)
    assert password_at >= 0, statements
    assert revoke_at >= 0, statements
    assert password_at < revoke_at, [statements[password_at], statements[revoke_at]]


# --------------------------------------------------------------------------- #
# Review fix (Important): `delete_user` used to DELETE FROM auth_sessions before it
# locked the `users` row — the mirror image of change_password / reset_user_password,
# which lock users → auth_sessions. Two handlers that take the same pair of locks in
# opposite orders deadlock on PostgreSQL when they race on one user, so delete_user
# must take the `users` row lock first as well.
# --------------------------------------------------------------------------- #

USERS_ROW_LOCK = r"SELECT\b.*\bFROM users\b.*\bFOR UPDATE\b"
SESSIONS_DELETE = r"DELETE FROM auth_sessions\b"
USERS_DELETE = r"DELETE FROM users\b"


def _index_matching(statements: list[str], pattern: str) -> int:
    """Position of the first traced statement matching `pattern` (whitespace collapsed)."""
    for index, statement in enumerate(statements):
        if re.search(pattern, " ".join(statement.split()), re.IGNORECASE):
            return index
    return -1


def test_delete_user_locks_the_user_row_before_touching_auth_sessions(ordered_engine, traced_env):
    """The `users` row lock is taken before the first statement against `auth_sessions`."""
    from backend.app.models import AuthSession

    client, db, statements = traced_env
    assert db.autoflush is False  # the production setting these ordering tests exist for
    victim_id = db.scalar(select(User).where(User.username == "syn-manager")).id
    assert login(client, username="syn-manager").status_code == 200
    client.cookies.clear()
    headers = admin_bearer(client)
    db.expire_all()
    # There must be rows under `auth_sessions` for the delete to lock, or the ordering
    # this test is about would never arise.
    assert db.scalars(select(AuthSession).where(AuthSession.user_id == victim_id)).all() != []
    statements.clear()  # trace the delete request only

    deleted = client.delete(f"/api/v1/users/{victim_id}", headers=headers)
    assert deleted.status_code == 200, deleted.text

    sessions_at = _index_matching(statements, SESSIONS_DELETE)
    user_at = _index_matching(statements, USERS_DELETE)
    lock_at = _index_matching(statements, USERS_ROW_LOCK)
    assert sessions_at >= 0, statements
    assert user_at >= 0, statements

    if ordered_engine.dialect.name == "postgresql":
        assert lock_at >= 0, statements  # `SELECT ... FOR UPDATE` really reached the server
        assert lock_at < sessions_at, [statements[lock_at], statements[sessions_at]]
        assert lock_at < user_at, [statements[lock_at], statements[user_at]]
    else:
        # SQLite has no row locks and its dialect renders no FOR UPDATE clause, so this
        # run proves the behaviour only; PostgreSQL above is where the order is enforced.
        assert lock_at == -1, statements

    # Both backends: the user is gone and took its sessions with it.
    db.expire_all()
    assert db.get(User, victim_id) is None
    assert db.scalars(select(AuthSession).where(AuthSession.user_id == victim_id)).all() == []


GATE_SECONDS = 2.0


@pytest.fixture
def deadlock_engine():
    """A PostgreSQL database of its own for the delete/reset race.

    PostgreSQL only: row locks and deadlock detection are the entire subject here and
    SQLite has neither, so there is nothing a SQLite run could prove.
    """
    with _throwaway_pg_engine("sigma_deadlock_test") as engine:
        yield engine


def test_concurrent_reset_and_delete_of_one_user_do_not_deadlock(deadlock_engine, monkeypatch):
    """An admin password reset and a delete racing on one user must not deadlock.

    The interleaving is forced rather than hoped for: the reset is parked holding its
    `users` row lock (its flush has already run) and the delete is released into that
    window. Under the old order the delete took the `auth_sessions` locks first and then
    waited on `users` while the reset waited on `auth_sessions` — ABBA, and PostgreSQL
    killed one of them with `DeadlockDetected`. Taking `users` first, the delete simply
    blocks on the row lock, so the gate below times out — that timeout is the pass.
    """
    from fastapi import HTTPException

    from backend.app import routes as app_routes
    from backend.app.models import AuthSession
    from backend.app.platform.sessions import issue_session
    from backend.app.schemas import ResetPasswordRequest

    settings = make_settings()
    factory = production_sessionmaker(deadlock_engine)
    with factory() as seed:
        seed.add_all(
            [
                User(username="syn-admin", display_name="Syn Admin", password_hash=hash_password(PASSWORD), role="admin"),
                User(username="syn-manager", display_name="Syn Manager", password_hash=hash_password(PASSWORD), role="manager"),
            ]
        )
        seed.commit()
        admin_id = seed.scalar(select(User).where(User.username == "syn-admin")).id
        victim = seed.scalar(select(User).where(User.username == "syn-manager"))
        victim_id = victim.id
        for _ in range(2):  # live rows for the delete to lock
            issue_session(seed, victim, settings)

    users_locked = threading.Event()  # the reset holds the `users` row lock
    sessions_touched = threading.Event()  # the delete reached `auth_sessions`
    raced_sessions_first: list[bool] = []  # ...and did so *inside* the deadlock window
    delete_ident: list[int] = []

    def watch(conn, cursor, statement, parameters, context, executemany):
        if delete_ident and threading.get_ident() == delete_ident[0] and "auth_sessions" in statement.lower():
            sessions_touched.set()

    event.listen(deadlock_engine, "before_cursor_execute", watch)
    real_revoke = app_routes.revoke_user_sessions

    def gated_revoke(db, user_id):
        # `reset_user_password` has flushed `UPDATE users` by now, so its row lock is held
        # and `auth_sessions` has not been touched yet: exactly the deadlock window.
        users_locked.set()
        raced_sessions_first.append(sessions_touched.wait(timeout=GATE_SECONDS))
        return real_revoke(db, user_id)

    monkeypatch.setattr(app_routes, "revoke_user_sessions", gated_revoke)

    def reset_worker():
        with factory() as db:
            admin = db.get(User, admin_id)
            return app_routes.reset_user_password(
                victim_id,
                ResetPasswordRequest(temp_password=NEW_PASSWORD),
                _direct_call_request(admin),
                db=db,
                admin=admin,
            )

    def delete_worker():
        delete_ident.append(threading.get_ident())
        with factory() as db:
            admin = db.get(User, admin_id)  # plain SELECT: takes no lock, blocks on none
            assert users_locked.wait(timeout=30), "the reset never reached its row lock"
            return app_routes.delete_user(
                victim_id, _direct_call_request(admin), db=db, admin=admin,
            )

    results: dict[str, object] = {}

    def runner(name, work):
        def run() -> None:
            try:
                results[name] = work()
            except BaseException as exc:  # kept, not swallowed: asserted on below
                results[name] = exc

        return threading.Thread(target=run, name=name)

    threads = [runner("reset", reset_worker), runner("delete", delete_worker)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            assert not thread.is_alive(), f"{thread.name} never finished: {results}"
    finally:
        event.remove(deadlock_engine, "before_cursor_execute", watch)

    assert users_locked.is_set()  # the race window really opened

    # The claim itself: neither side was killed by the deadlock detector, and one of
    # them committed. A loser is only allowed to lose by finding the user already gone.
    for name, outcome in results.items():
        assert "deadlock" not in str(outcome).lower(), (name, repr(outcome))
        if isinstance(outcome, HTTPException):
            assert outcome.status_code == 404, (name, outcome.status_code, outcome.detail)
        else:
            assert not isinstance(outcome, BaseException), (name, repr(outcome))
    assert any(not isinstance(outcome, BaseException) for outcome in results.values()), results

    # And the reason there was no deadlock: the delete was parked on the `users` lock for
    # the whole window, so it never held an `auth_sessions` lock the reset had to wait on.
    assert raced_sessions_first == [False], raced_sessions_first
    assert sessions_touched.is_set()  # it did delete them — afterwards, in its own turn

    with factory() as check:
        remaining = check.scalars(select(AuthSession).where(AuthSession.user_id == victim_id)).all()
        if isinstance(results["delete"], BaseException):
            assert check.get(User, victim_id) is not None  # the delete lost, cleanly
            assert remaining and all(row.revoked_at is not None for row in remaining)
        else:
            assert check.get(User, victim_id) is None
            assert remaining == []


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
        try:
            outcome = work()
        except Exception as exc:  # kept, not swallowed: it shows up in the assertion below
            outcome = exc
        with guard:
            results.append(outcome)

    threads = [threading.Thread(target=runner) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == count
    return results


def test_concurrent_failed_reservations_share_one_budget():
    """Concurrent attempts that all turn out to be failures share one budget, not one each."""
    ratelimit.reset()
    try:

        def attempt():
            token = ratelimit.reserve(RACE_CLIENT)
            if token is not None:
                ratelimit.fail(RACE_CLIENT, token)  # this attempt was a wrong password
            return token

        tokens = _run_concurrently(attempt, CONCURRENT_ATTEMPTS)
        granted = [token for token in tokens if token is not None]
        assert len(granted) == ratelimit.MAX_ATTEMPTS, tokens
        assert len(set(granted)) == ratelimit.MAX_ATTEMPTS  # unique, so settling cannot alias
        assert ratelimit.snapshot() == {RACE_CLIENT: (ratelimit.MAX_ATTEMPTS, 0)}
        assert ratelimit.reserve(RACE_CLIENT) is None
    finally:
        ratelimit.reset()


def test_reserve_waits_for_pending_attempts_instead_of_refusing_them():
    """A full budget of *undecided* attempts delays the next one; it does not refuse it.

    This is the bug: pending reservations used to count as failures, so a sixth
    concurrent login was told 429 with zero failures on record. The outcome of the
    in-flight attempts is what decides, so `reserve()` waits for one of them.
    """
    ratelimit.reset()
    try:
        tokens = [ratelimit.reserve(RACE_CLIENT) for _ in range(ratelimit.MAX_ATTEMPTS)]
        assert all(token is not None for token in tokens)
        assert ratelimit.snapshot() == {RACE_CLIENT: (0, ratelimit.MAX_ATTEMPTS)}

        waited: list[int | None] = []
        waiter = threading.Thread(target=lambda: waited.append(ratelimit.reserve(RACE_CLIENT)))
        waiter.start()
        waiter.join(timeout=0.3)
        assert waiter.is_alive(), f"reserve() refused instead of waiting: {waited}"

        ratelimit.release(RACE_CLIENT, tokens[0])  # one in-flight attempt proves valid
        waiter.join(timeout=10)
        assert not waiter.is_alive(), "reserve() never woke after a slot was freed"
        assert waited and waited[0] is not None, waited  # admitted, not refused
    finally:
        ratelimit.reset()


def test_reserve_refuses_once_the_pending_attempts_settle_as_failures():
    """The waiter is admitted or refused by the *outcome* of the attempts it waited for."""
    ratelimit.reset()
    try:
        tokens = [ratelimit.reserve(RACE_CLIENT) for _ in range(ratelimit.MAX_ATTEMPTS)]
        waited: list[int | None] = []
        waiter = threading.Thread(target=lambda: waited.append(ratelimit.reserve(RACE_CLIENT)))
        waiter.start()
        waiter.join(timeout=0.3)
        assert waiter.is_alive()

        for token in tokens:  # every one of them was a wrong password
            ratelimit.fail(RACE_CLIENT, token)
        waiter.join(timeout=10)
        assert waited == [None], waited  # budget spent by confirmed failures → 429
    finally:
        ratelimit.reset()


def test_settling_a_reservation_twice_is_a_no_op():
    """`release()` after `fail()` must not refund a charged failure — the login routes
    settle on the failure path and then hit an idempotent `release()` in their `finally`."""
    ratelimit.reset()
    try:
        token = ratelimit.reserve(RACE_CLIENT)
        ratelimit.fail(RACE_CLIENT, token)
        assert ratelimit.snapshot() == {RACE_CLIENT: (1, 0)}
        ratelimit.release(RACE_CLIENT, token)  # the backstop in the route's finally
        assert ratelimit.snapshot() == {RACE_CLIENT: (1, 0)}

        other = ratelimit.reserve(RACE_CLIENT)
        ratelimit.release(RACE_CLIENT, other)
        ratelimit.release(RACE_CLIENT, other)
        ratelimit.fail(RACE_CLIENT, other)  # already settled: charges nothing
        assert ratelimit.snapshot() == {RACE_CLIENT: (1, 0)}
    finally:
        ratelimit.reset()


@pytest.fixture
def threaded_env(tmp_path):
    """Login client with a *per-request* DB session, so threads never share a Session."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'threaded.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = production_sessionmaker(engine)  # production settings, autoflush included
    with factory() as seed:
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
        with factory() as db:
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


def _login_status(password: str = PASSWORD, username: str = "syn-admin") -> int:
    """One login on a client of its own, so concurrent threads never share a cookie jar."""
    client = TestClient(app)
    try:
        return login(client, username=username, password=password).status_code
    finally:
        client.close()


def _hold_every_password_check(monkeypatch, module, parties: int, timeout: float = 20.0) -> dict:
    """Park every password check at a barrier of `parties`, so exactly that many attempts
    are provably inside bcrypt at the same instant. Returns a live concurrency tally.

    A barrier that times out raises `BrokenBarrierError` out of `check_password`, which is
    also the exception-safety case: the login route must still settle its reservation.
    """
    real = module.check_password
    barrier = threading.Barrier(parties)
    tally = {"in_flight": 0, "peak": 0, "entered": 0}
    guard = threading.Lock()

    def gated(password: str, password_hash: str) -> bool:
        with guard:
            tally["in_flight"] += 1
            tally["entered"] += 1
            tally["peak"] = max(tally["peak"], tally["in_flight"])
        try:
            barrier.wait(timeout=timeout)
        finally:
            with guard:
                tally["in_flight"] -= 1
        return real(password, password_hash)

    monkeypatch.setattr(module, "check_password", gated)
    return tally


def test_concurrent_valid_logins_are_never_rate_limited(threaded_env, monkeypatch):
    """Ten valid logins at once, all 200: the budget is for *failures*, and there are none.

    `MAX_ATTEMPTS` of them sit inside the password check simultaneously (the barrier
    proves it) and the rest wait for those to settle instead of being refused. Counting
    pending reservations as failures — the shape this replaces — answered 429 to five of
    these ten with zero wrong passwords on record.
    """
    from backend.app.platform import routes as platform_routes

    tally = _hold_every_password_check(monkeypatch, platform_routes, ratelimit.MAX_ATTEMPTS)
    codes = _run_concurrently(_login_status, 10)
    assert codes == [200] * 10, codes
    assert 429 not in codes, codes
    assert tally["peak"] == ratelimit.MAX_ATTEMPTS, tally  # the budget was full of pending attempts
    assert tally["entered"] == 10, tally  # every attempt reached the password check
    assert ratelimit.snapshot() == {}  # every reservation settled, and the emptied key dropped


def test_concurrent_failed_logins_cannot_exceed_the_failure_budget(threaded_env, monkeypatch):
    """18 simultaneous wrong-password logins for one client: exactly 5 reach auth, 13 are 429."""
    from backend.app.platform import routes as platform_routes

    tally = _hold_every_password_check(monkeypatch, platform_routes, ratelimit.MAX_ATTEMPTS)
    codes = _run_concurrently(lambda: _login_status(password="wrong"), CONCURRENT_ATTEMPTS)
    assert set(codes) == {401, 429}, codes
    assert codes.count(401) == ratelimit.MAX_ATTEMPTS, codes
    assert codes.count(429) == CONCURRENT_ATTEMPTS - ratelimit.MAX_ATTEMPTS, codes
    # Only the five admitted attempts ever reached bcrypt; the other 13 never got a slot.
    assert tally["entered"] == ratelimit.MAX_ATTEMPTS, tally
    # The budget is spent by confirmed failures, so the right password is refused too.
    assert _login_status() == 429


def test_prior_failures_do_not_rate_limit_concurrent_valid_logins(threaded_env):
    """Four failures on record still leave one slot: six concurrent valid logins all pass.

    They serialize through that last slot rather than taking a 429, and none of them
    spends it — so the sixth wrong password is still the one that triggers the lockout.
    """
    for _ in range(ratelimit.MAX_ATTEMPTS - 1):
        assert _login_status(password="wrong") == 401
    assert list(ratelimit.snapshot().values()) == [(ratelimit.MAX_ATTEMPTS - 1, 0)]

    codes = _run_concurrently(_login_status, 6)
    assert codes == [200] * 6, codes
    assert list(ratelimit.snapshot().values()) == [(ratelimit.MAX_ATTEMPTS - 1, 0)]

    assert _login_status(password="wrong") == 401  # the fifth failure fills the budget
    assert _login_status(password="wrong") == 429
    assert _login_status() == 429  # and the lockout covers valid credentials too


def test_valid_logins_refund_their_reservation_and_leave_no_state(threaded_env):
    """A correct password refunds its slot, so a busy user is never locked out of their account."""
    client = threaded_env
    for attempt in range(ratelimit.MAX_ATTEMPTS * 3):
        client.cookies.clear()
        resp = login(client)
        assert resp.status_code == 200, (attempt, resp.status_code, resp.text)
    assert ratelimit.snapshot() == {}  # every reservation refunded, and the emptied key dropped


LOGIN_ROUTES = [
    ("backend.app.platform.routes", "/api/v1/platform/auth/login"),
    ("backend.app.routes", "/api/v1/auth/login"),
]


@pytest.mark.parametrize("module_path,login_path", LOGIN_ROUTES)
def test_an_unexpected_exception_during_login_never_leaks_a_reservation(
    threaded_env, monkeypatch, module_path, login_path
):
    """A crash between `reserve()` and settling would strand every later login in
    `reserve()`'s wait. Both login routes settle in a `finally`, so the slot comes back
    even on a 500 — and comes back as a refund, not as a charged failure."""
    import importlib

    module = importlib.import_module(module_path)

    def exploding(password: str, password_hash: str) -> bool:
        raise RuntimeError("synthetic failure inside the password check")

    monkeypatch.setattr(module, "check_password", exploding)
    body = {"username": "syn-admin", "password": PASSWORD}
    for _ in range(ratelimit.MAX_ATTEMPTS + 2):
        client = TestClient(app, raise_server_exceptions=False)
        try:
            assert client.post(login_path, json=body).status_code == 500
        finally:
            client.close()
    assert ratelimit.snapshot() == {}  # nothing pending, and nothing charged as a failure

    monkeypatch.undo()
    client = TestClient(app)
    try:
        assert client.post(login_path, json=body).status_code == 200  # intact, not wedged
    finally:
        client.close()


def test_reserve_and_settle_prune_expired_failures_and_empty_keys(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(ratelimit, "time", clock)
    ratelimit.reset()
    try:
        tokens = [ratelimit.reserve("198.51.100.4") for _ in range(ratelimit.MAX_ATTEMPTS)]
        assert all(token is not None for token in tokens)
        assert ratelimit.snapshot() == {"198.51.100.4": (0, ratelimit.MAX_ATTEMPTS)}

        # A refund frees one slot and charges nothing...
        ratelimit.release("198.51.100.4", tokens[-1])
        assert ratelimit.snapshot() == {"198.51.100.4": (0, ratelimit.MAX_ATTEMPTS - 1)}
        # ...a failure frees the slot too, but leaves its timestamp behind.
        ratelimit.fail("198.51.100.4", tokens[0])
        assert ratelimit.snapshot() == {"198.51.100.4": (1, ratelimit.MAX_ATTEMPTS - 2)}

        # Settling a key's only reservation as valid leaves nothing, so the key is dropped.
        ratelimit.reset()
        solo = ratelimit.reserve("198.51.100.5")
        ratelimit.release("198.51.100.5", solo)
        assert ratelimit.snapshot() == {}

        # Confirmed failures fall out of the window, and emptied keys are swept by any call.
        ratelimit.record_failure("198.51.100.6")
        clock.now += ratelimit.WINDOW_SECONDS + 1
        ratelimit.record_failure("198.51.100.6")
        assert ratelimit.snapshot() == {"198.51.100.6": (1, 0)}
        clock.now += ratelimit.WINDOW_SECONDS + 1
        ratelimit.record_failure(RACE_CLIENT)
        assert set(ratelimit.snapshot()) == {RACE_CLIENT}

        # Settling a token the window no longer knows about is a harmless no-op either way.
        ratelimit.release("198.51.100.6", 10**9)
        ratelimit.fail("198.51.100.6", 10**9)
        assert set(ratelimit.snapshot()) == {RACE_CLIENT}
    finally:
        ratelimit.reset()


# --------------------------------------------------------------------------- #
# Review fix (Minor): every `time.monotonic()` read must happen *inside* `_lock`.
# A timestamp read before the lock can be older than one a thread that won the lock
# already appended, and `_prune` only pops from the head of `confirmed_failures` —
# so an out-of-order entry pins every newer failure in the window and keeps a client
# locked out past it.
# --------------------------------------------------------------------------- #

CLOCK_PROBE_CLIENT = "198.51.100.8"


class _LockProbeClock:
    """Monotonic clock that records whether `ratelimit`'s lock was held on each read."""

    def __init__(self) -> None:
        self.ticks = 0
        self.held: list[bool] = []

    def monotonic(self) -> float:
        self.held.append(ratelimit._lock.locked())
        self.ticks += 1
        return float(self.ticks)


class _HandshakeClock:
    """A monotonic clock that parks its first caller until a second thread has charged.

    Read inside the lock, the first caller parks *holding* the lock, the second thread
    cannot get in to charge, and the wait times out — that timeout is the passing case.
    Read outside the lock, the second thread records its newer timestamp first and the
    first caller then appends an older one behind it.
    """

    def __init__(self) -> None:
        self.first_read = threading.Event()
        self.released = threading.Event()
        self._parked = False

    def monotonic(self) -> float:
        value = time.monotonic()
        if not self._parked:
            self._parked = True
            self.first_read.set()
            self.released.wait(timeout=GATE_SECONDS)
        return value


def test_every_rate_limit_clock_read_happens_under_the_lock(monkeypatch):
    clock = _LockProbeClock()
    monkeypatch.setattr(ratelimit, "time", clock)
    ratelimit.reset()
    try:
        token = ratelimit.reserve(CLOCK_PROBE_CLIENT)
        ratelimit.fail(CLOCK_PROBE_CLIENT, token)  # _settle(failed=True)
        ratelimit.release(CLOCK_PROBE_CLIENT, ratelimit.reserve(CLOCK_PROBE_CLIENT))
        ratelimit.record_failure(CLOCK_PROBE_CLIENT)
        ratelimit.allow(CLOCK_PROBE_CLIENT)
        ratelimit.snapshot()
        assert clock.held, "no clock read was observed at all"
        assert all(clock.held), clock.held
    finally:
        ratelimit.reset()


@pytest.mark.parametrize("entry", ["settle", "record_failure"])
def test_failure_timestamps_stay_monotonic_under_contention(entry, monkeypatch):
    """Two threads charging a failure at once leave `confirmed_failures` in order."""
    ratelimit.reset()
    try:
        if entry == "settle":
            tokens = [ratelimit.reserve(CLOCK_PROBE_CLIENT) for _ in range(2)]  # on the real clock
            assert all(token is not None for token in tokens)

            def charge(index: int) -> None:
                ratelimit.fail(CLOCK_PROBE_CLIENT, tokens[index])

        else:

            def charge(index: int) -> None:
                ratelimit.record_failure(CLOCK_PROBE_CLIENT)

        clock = _HandshakeClock()
        monkeypatch.setattr(ratelimit, "time", clock)

        first = threading.Thread(target=lambda: charge(0), name="first-charge")

        def second_charge() -> None:
            charge(1)
            clock.released.set()  # only reached if the first caller is not holding the lock

        second = threading.Thread(target=second_charge, name="second-charge")
        first.start()
        assert clock.first_read.wait(timeout=30), "the clock was never read"
        second.start()
        for thread in (first, second):
            thread.join(timeout=30)
            assert not thread.is_alive(), f"{thread.name} never finished"

        stamps = list(ratelimit._windows[CLOCK_PROBE_CLIENT].confirmed_failures)
        assert len(stamps) == 2, stamps
        assert stamps == sorted(stamps), stamps
    finally:
        ratelimit.reset()


# --------------------------------------------------------------------------- #
# Review fix (Important): a login that verified the *old* password must not
# issue a session when a reset/change/deactivation commits while bcrypt is in
# flight. The guard is a conditional UPDATE on the user row, checked by rowcount.
# --------------------------------------------------------------------------- #


@pytest.fixture
def race_env(tmp_path):
    """Request session plus a second, independent session on one file database.

    Both use production's settings (`autoflush=False`): with autoflush on, the Core
    UPDATE inside `revoke_user_sessions` would silently flush the pending password
    write for free and the race these tests describe would be ordered by accident.
    """
    engine = create_engine(
        f"sqlite:///{tmp_path / 'race.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = production_sessionmaker(engine)
    db = factory()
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
    """An admin-style reset committed from another session: new hash + session revocation.

    Mirrors `reset_user_password` statement for statement, flush included — the point of
    the flush is that `UPDATE users` reaches the server before `UPDATE auth_sessions`.
    """
    from backend.app.platform.sessions import revoke_user_sessions

    with production_sessionmaker(engine)() as other:
        victim = other.scalar(select(User).where(User.username == username))
        victim.password_hash = hash_password(NEW_PASSWORD)
        other.flush()
        revoke_user_sessions(other, victim.id)
        other.commit()


def _commit_deactivation(engine, username: str) -> None:
    with production_sessionmaker(engine)() as other:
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
    assert list(ratelimit.snapshot().values()) == [(1, 0)]  # charged as a failure, not refunded


@pytest.mark.parametrize("operation", ["self-change", "admin-reset"])
def test_password_rotation_invalidates_legacy_bearer(env, operation):
    client, db, _ = env
    issued = client.post("/api/v1/auth/login", json={"username": "syn-manager", "password": PASSWORD})
    assert issued.status_code == 200
    headers = {"Authorization": f"Bearer {issued.json()['data']['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    if operation == "self-change":
        changed = client.post(
            "/api/v1/auth/change-password", headers=headers,
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )
    else:
        victim_id = db.scalar(select(User).where(User.username == "syn-manager")).id
        changed = client.post(
            f"/api/v1/users/{victim_id}/reset-password", headers=admin_bearer(client),
            json={"temp_password": NEW_PASSWORD},
        )
    assert changed.status_code == 200, changed.text
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert client.get("/api/v1/attendance/today", headers=headers).status_code == 401
    fresh = client.post("/api/v1/auth/login", json={"username": "syn-manager", "password": NEW_PASSWORD})
    assert fresh.status_code == 200
    fresh_headers = {"Authorization": f"Bearer {fresh.json()['data']['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=fresh_headers).status_code == 200


def _direct_call_request(user):
    """A `Request` for a direct call to a route function.

    These routes read the credential they authenticated with off `request.state`, which
    FastAPI supplies in a real request. A direct call has to build one — and building it
    from the account's live hash is what a genuine bearer request would have captured.
    """
    from datetime import timedelta

    from starlette.requests import Request

    from backend.app.auth import CREDENTIAL_STATE_ATTRIBUTE, RequestCredential
    from backend.app.db import utc_now
    from backend.app.platform.sessions import hash_token

    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    setattr(
        request.state,
        CREDENTIAL_STATE_ATTRIBUTE,
        RequestCredential(
            kind="bearer",
            user_id=user.id,
            password_hash_digest=hash_token(user.password_hash),
            expires_at=utc_now() + timedelta(hours=1),
        ),
    )
    return request


@pytest.mark.parametrize("operation", ["self-change", "admin-reset"])
def test_password_rotation_locks_user_before_verification_and_writes(env, monkeypatch, operation):
    """Inspect real ORM statements before SQLite drops FOR UPDATE during compilation."""
    from sqlalchemy.dialects import postgresql

    from backend.app import routes
    from backend.app.schemas import ChangePasswordRequest, ResetPasswordRequest

    _, db, _ = env
    db.autoflush = False
    user = db.scalar(select(User).where(User.username == "syn-manager"))
    admin = db.scalar(select(User).where(User.username == "syn-admin"))
    events = []

    def observe(state):
        statement = state.statement
        if state.is_update and getattr(getattr(statement, "table", None), "name", None) == "users":
            compiled = statement.compile(dialect=postgresql.dialect())
            if "password_hash" in compiled.params:
                # The self-change writes with a compare-and-swap on the hash it just
                # verified, not an ORM flush, so this Core UPDATE is the password write.
                events.append("write")
            else:
                # SQLite has no row locks, so `lock_users` satisfies position 1 with a
                # no-op `users` write that takes the engine-wide write lock up front.
                # Self-assignment, so the only bind is the `id` predicate.
                assert "SET updated_at=users.updated_at" in str(compiled), str(compiled)
                events.append("lock")
            return
        if getattr(statement, "_for_update_arg", None) is not None:
            compiled = statement.compile(dialect=postgresql.dialect())
            sql = str(compiled)
            assert "FROM users" in sql
            # The row a write owns is FOR UPDATE; the acting admin's own row is FOR SHARE
            # (W5 — the mode that does not conflict with a delivery write's foreign-key
            # lock). Which row gets which is asserted in `test_w5_admin_writes.py`.
            assert "FOR UPDATE" in sql or "FOR SHARE" in sql, sql
            assert "users.id" in sql
            # `lock_users` binds an `IN` list; the self-change binds a scalar `id`.
            bound: set[int] = set()
            for value in compiled.params.values():
                bound.update(value if isinstance(value, list) else [value])
            assert bound & {user.id, admin.id}, bound
            events.append("lock")

    def flushed(session, context, instances):
        if user in session.dirty:
            events.append("flush")

    real_check, real_hash, real_revoke = routes.check_password, routes._hash_or_422, routes.revoke_user_sessions

    def check(password, password_hash):
        events.append("verify")
        return real_check(password, password_hash)

    def hashed(password):
        events.append("hash")
        return real_hash(password)

    def revoke(session, user_id):
        events.append("revoke")
        return real_revoke(session, user_id)

    monkeypatch.setattr(routes, "check_password", check)
    monkeypatch.setattr(routes, "_hash_or_422", hashed)
    monkeypatch.setattr(routes, "revoke_user_sessions", revoke)
    event.listen(db, "do_orm_execute", observe)
    event.listen(db, "before_flush", flushed)
    try:
        if operation == "self-change":
            routes.change_password(
                ChangePasswordRequest(current_password=PASSWORD, new_password=NEW_PASSWORD),
                _direct_call_request(user), db, user,
            )
        else:
            routes.reset_user_password(
                user.id, ResetPasswordRequest(temp_password=NEW_PASSWORD),
                _direct_call_request(admin), db, admin,
            )
    finally:
        event.remove(db, "do_orm_execute", observe)
        event.remove(db, "before_flush", flushed)
    # Self-change: lock, verify the old hash, hash the new one, CAS-write `users`, then
    # revoke. Admin reset takes position 1 on *two* rows (the acting admin's and the
    # target's, ascending id) and still writes through the ORM flush. Both keep the
    # users -> auth_sessions lock order that claim_login and delete_user also take, and
    # in both the W5 credential recheck sits between the lock and the write as an
    # ordinary SELECT, which is why it adds no event here.
    #
    # The admin reset hashes **before** its locks (r3): ~300 ms of bcrypt under SQLite's
    # engine-wide write lock would serialize every other writer, so the new password is
    # hashed first and its 422 is deferred to after the target lookup, leaving the error
    # order a caller sees unchanged. The self-change already hashed inside its row lock
    # and keeps that order, because its `FOR UPDATE` is a plain SELECT on SQLite and the
    # write lock is taken after both bcrypt calls, immediately before the recheck.
    expected = (
        ["lock", "verify", "hash", "write", "revoke"] if operation == "self-change"
        else ["hash", "lock", "lock", "flush", "revoke"]
    )
    assert events == expected


def test_self_change_rechecks_hash_after_concurrent_reset(race_env):
    """A User loaded by auth must be refreshed by the lock query before checking its hash.

    The refusal is a **401**: the reset moved the stored password away from the revision
    this credential authenticated against, and that is now compared before bcrypt runs
    (W5 cleanup item 1), so the request is refused as a dead credential rather than as a
    wrong password. What the test guards is unchanged — a cached pre-reset hash must not
    authorize an overwrite, and the reset's password still stands below.
    """
    from fastapi import HTTPException

    from backend.app import routes
    from backend.app.auth import check_password
    from backend.app.schemas import ChangePasswordRequest

    _, db, engine = race_env
    cached_user = db.scalar(select(User).where(User.username == "syn-manager"))
    _commit_password_reset(engine, "syn-manager")
    with pytest.raises(HTTPException) as exc:
        routes.change_password(
            ChangePasswordRequest(current_password=PASSWORD, new_password="synthetic-third-password"),
            _direct_call_request(cached_user), db, cached_user,
        )
    assert exc.value.status_code == 401
    db.rollback()
    with production_sessionmaker(engine)() as check:
        current = check.get(User, cached_user.id)
        assert check_password(NEW_PASSWORD, current.password_hash)

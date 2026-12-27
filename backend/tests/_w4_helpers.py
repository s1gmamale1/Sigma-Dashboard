"""Shared fixtures and drivers for the W4 delivery suites. Synthetic data only.

Two environments:

- ``env`` — the fast one: in-memory (or the session's PostgreSQL) database, one
  shared session, exactly like the W3 suites.
- ``file_env`` — a **file-backed** SQLite database (or PostgreSQL when
  ``SIGMA_TEST_PG_URL`` is set) with a *fresh session per request*, which is what
  makes real concurrent requests from threads observable. An in-memory SQLite
  database cannot show write contention: there is nothing for a second connection
  to contend with.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app import ratelimit
from backend.app.config import Settings, get_settings
from backend.app.db import Base, get_db
from backend.app.main import create_app
from backend.app.models import User
from backend.tests._pg_helper import truncate_all
from backend.tests.conftest import PASSWORD_HASH, user_headers

PREFIX = "/api/v1/platform/projects"

#: Synthetic accounts every W4 suite shares. Two managers and two viewers exist so
#: "a *different* manager accepts" and "a non-member" are both expressible.
ACCOUNTS = (
    ("admin", "admin"),
    ("admin2", "admin"),
    ("manager", "manager"),
    ("manager2", "manager"),
    ("viewer", "viewer"),
    ("viewer2", "viewer"),
    ("inactive", "viewer"),
)


def _settings() -> Settings:
    return Settings(
        _env_file=None, jwt_secret="synthetic-w4-jwt-signing-key-1234567",
        viper_token="synthetic-w4-ingest-key", session_cookie_secure=False,
        sheet_sync_enabled=False, google_credentials_path=None,
        frontend_dist_path="/nonexistent-w4-frontend", hq_control_creds_path="",
    )


def seed_accounts(db: Session) -> None:
    db.add_all([
        User(username=name, display_name=name.title(), role=role, password_hash=PASSWORD_HASH)
        for name, role in ACCOUNTS
    ])
    db.commit()
    db.execute(User.__table__.update().where(User.username == "inactive").values(active=False))
    db.commit()


@pytest.fixture
def env(db_engine) -> Iterator[tuple[TestClient, Session, Settings]]:
    settings = _settings()
    application = create_app()
    with Session(db_engine) as db:
        seed_accounts(db)
        application.dependency_overrides[get_db] = lambda: db
        application.dependency_overrides[get_settings] = lambda: settings
        ratelimit.reset()
        client = TestClient(application)  # No lifespan: never initialize the runtime DB.
        try:
            yield client, db, settings
        finally:
            client.close()
            application.dependency_overrides.clear()


@pytest.fixture
def file_env(tmp_path, pg_engine, pg_test_url) -> Iterator[tuple[TestClient, sessionmaker, Settings]]:
    """A client whose requests each get their own session on a *real* shared database.

    PostgreSQL when ``SIGMA_TEST_PG_URL`` is set (the session's throwaway database,
    truncated first), file-backed SQLite otherwise.
    """
    if pg_engine is None:
        engine = create_engine(f"sqlite:///{tmp_path / 'w4.db'}")
        Base.metadata.create_all(engine)
    else:
        assert pg_test_url is not None and pg_test_url.database
        truncate_all(pg_engine, pg_test_url.database)
        engine = pg_engine
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with factory() as db:
        seed_accounts(db)

    def per_request_session():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    settings = _settings()
    application = create_app()
    application.dependency_overrides[get_db] = per_request_session
    application.dependency_overrides[get_settings] = lambda: settings
    ratelimit.reset()
    client = TestClient(application)
    try:
        yield client, factory, settings
    finally:
        client.close()
        application.dependency_overrides.clear()
        if pg_engine is None:
            engine.dispose()


# --------------------------------------------------------------------------- #
# Request helpers.
# --------------------------------------------------------------------------- #


def headers(settings, username, *, key=None, if_match=None):
    sent = user_headers(settings, username)
    if key is not None:
        sent["Idempotency-Key"] = key
    if if_match is not None:
        sent["If-Match"] = if_match if isinstance(if_match, str) else f'"{if_match}"'
    return sent


def envelope(response, status_code, *, code=None):
    """The exact envelope contract; coded delivery errors may carry `error.details`."""
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"data", "meta", "error"}
    if status_code < 300:
        assert body["error"] is None and body["data"] is not None
    else:
        assert body["data"] is None
        assert set(body["error"]) == {"code", "message", "details"}
        assert body["error"]["code"] == (code or "HTTP_ERROR"), body["error"]
    return body


def data_of(response, status_code, *, code=None):
    return envelope(response, status_code, code=code)["data"]


def user_id(db, username):
    return db.scalar(select(User.id).where(User.username == username))


def make_project(client, settings, username="admin", *, slug="alpha", key=None):
    response = client.post(
        PREFIX,
        json={"slug": slug, "name": slug.title()},
        headers=headers(settings, username, key=key or f"create-{slug}"),
    )
    return data_of(response, 201)


def add_member(client, settings, project_id, target_id, *, kind="member", actor="admin", key=None):
    response = client.post(
        f"{PREFIX}/{project_id}/members",
        json={"user_id": target_id, "kind": kind},
        headers=headers(settings, actor, key=key or f"member-{project_id}-{target_id}"),
    )
    return data_of(response, 201)


def make_task(
    client,
    settings,
    project_id,
    *,
    weight=1,
    title="Task",
    assignee=None,
    milestone_id=None,
    actor="admin",
    key=None,
):
    body = {"title": title, "weight": weight}
    if assignee is not None:
        body["assignee_user_id"] = assignee
    if milestone_id is not None:
        body["milestone_id"] = milestone_id
    response = client.post(
        f"{PREFIX}/{project_id}/tasks",
        json=body,
        headers=headers(settings, actor, key=key or f"task-{project_id}-{title}"),
    )
    return data_of(response, 201)


def patch_task(client, settings, project_id, task, body, *, actor="admin", status_code=200, code=None):
    response = client.patch(
        f"{PREFIX}/{project_id}/tasks/{task['id']}",
        json=body,
        headers=headers(settings, actor, if_match=task["version"]),
    )
    return envelope(response, status_code, code=code)["data"]


def task_action(
    client, settings, project_id, task, action, *, actor="admin", body=None, status_code=200, code=None
):
    response = client.post(
        f"{PREFIX}/{project_id}/tasks/{task['id']}/{action}",
        json=body if body is not None else {},
        headers=headers(settings, actor, if_match=task["version"]),
    )
    return envelope(response, status_code, code=code)["data"]


def advance_to_in_review(client, settings, project_id, task, *, submitter="viewer"):
    """`todo → in_progress → in_review`, submitted by `submitter`."""
    moved = patch_task(client, settings, project_id, task, {"status": "in_progress"})
    return task_action(client, settings, project_id, moved, "submit", actor=submitter)


def progress_of(client, settings, project_id, *, actor="admin"):
    return data_of(client.get(f"{PREFIX}/{project_id}/progress", headers=headers(settings, actor)), 200)

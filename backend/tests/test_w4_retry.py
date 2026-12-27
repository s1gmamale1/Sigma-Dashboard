"""§3.6: lock contention is not a conflict — bounded whole-transaction retry."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from backend.app.models import (
    AuditLog,
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryTask,
    IdempotencyRecord,
)
from backend.app.platform.delivery import concurrency
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    envelope,
    headers,
    make_project,
    make_task,
    user_id,
)


def _sqlite_busy():
    return OperationalError("UPDATE delivery_projects", {}, Exception("database is locked"))


def _pg_deadlock():
    """A PostgreSQL deadlock (`40P01`), recognised by SQLSTATE rather than by text."""

    class _Orig(Exception):
        pgcode = "40P01"

    return OperationalError("UPDATE delivery_projects", {}, _Orig("deadlock detected"))


@pytest.mark.parametrize("failure", [_sqlite_busy, _pg_deadlock], ids=["sqlite_busy", "pg_deadlock"])
def test_exhausted_contention_is_503_with_retry_after(env, monkeypatch, failure):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    attempts = []

    def busy(session, project_id, *, missing_ok=False):
        attempts.append(project_id)
        raise failure()

    monkeypatch.setattr(concurrency, "lock_project", busy)
    response = client.post(
        f"{PREFIX}/{project['id']}/milestones",
        json={"title": "Busy"},
        headers=headers(settings, "admin", key="ms1"),
    )
    body = envelope(response, 503, code="WRITE_CONFLICT_RETRY")
    assert body["error"]["details"] == {"attempts": concurrency.MAX_WRITE_ATTEMPTS}
    assert response.headers["Retry-After"] == "1"
    assert len(attempts) == concurrency.MAX_WRITE_ATTEMPTS


def test_a_retry_re_runs_authorization_and_the_later_decision_wins(env, monkeypatch):
    """A retry is a *fresh* transaction from the top: reusing anything read in the
    failed attempt would defeat the point of retrying."""
    client, db, settings = env
    project = make_project(client, settings, "manager")
    pid = project["id"]
    real_lock = concurrency.lock_project
    state = {"attempt": 0}

    def flip_then_lock(session, project_id, *, missing_ok=False):
        state["attempt"] += 1
        if state["attempt"] == 1:
            raise _sqlite_busy()
        # Authority is revoked between the failed attempt and the successful one.
        session.execute(
            DeliveryProjectMember.__table__.delete().where(DeliveryProjectMember.project_id == project_id)
        )
        return real_lock(session, project_id, missing_ok=missing_ok)

    monkeypatch.setattr(concurrency, "lock_project", flip_then_lock)
    response = client.post(
        f"{PREFIX}/{pid}/milestones", json={"title": "Too late"}, headers=headers(settings, "manager", key="ms1")
    )
    envelope(response, 404)
    assert state["attempt"] == 2


def test_a_retry_never_produces_two_effects(env, monkeypatch):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    real_lock = concurrency.lock_project
    state = {"attempt": 0}

    def busy_once(session, project_id, *, missing_ok=False):
        state["attempt"] += 1
        if state["attempt"] == 1:
            raise _pg_deadlock()
        return real_lock(session, project_id, missing_ok=missing_ok)

    monkeypatch.setattr(concurrency, "lock_project", busy_once)
    created = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "Once"}, headers=headers(settings, "admin", key="ms1")
        ),
        201,
    )
    assert created["title"] == "Once"
    assert state["attempt"] == 2
    db.expire_all()
    assert db.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.action == "delivery.milestone.created")
    ) == 1
    assert db.scalar(
        select(func.count()).select_from(IdempotencyRecord).where(IdempotencyRecord.key == "ms1")
    ) == 1
    # The lock bumped `write_seq` once per attempt that reached it, and nothing else.
    assert db.get(DeliveryProject, pid).write_seq == 1


def test_the_lock_leaves_updated_at_untouched(env):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    db.expire_all()
    before = db.get(DeliveryProject, project["id"])
    # Read the values out now: `db.get` returns the same identity-mapped instance, so
    # holding the object would silently compare the row against itself.
    stamp, version, seq = before.updated_at, before.version, before.write_seq
    make_task(client, settings, project["id"], title="Task", key="t1")
    db.expire_all()
    after = db.get(DeliveryProject, project["id"])
    # A task create must not make the project look edited.
    assert after.updated_at == stamp and after.version == version
    assert after.write_seq == seq + 1


def test_project_creation_takes_no_project_lock_yet_commits_atomically(env, monkeypatch):
    """§3.0.3: there is no project row to lock, and it must not invent one."""
    client, db, settings = env
    calls = []
    real_lock = concurrency.lock_project

    def tracking(session, project_id, *, missing_ok=False):
        calls.append(project_id)
        return real_lock(session, project_id, missing_ok=missing_ok)

    monkeypatch.setattr(concurrency, "lock_project", tracking)
    created = data_of(
        client.post(
            PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "admin", key="c1")
        ),
        201,
    )
    assert calls == []
    db.expire_all()
    # The project, the creator's manager membership, the audit row and the receipt all
    # landed together.
    assert db.get(DeliveryProject, created["id"]) is not None
    assert db.scalar(
        select(func.count()).select_from(DeliveryProjectMember).where(
            DeliveryProjectMember.project_id == created["id"], DeliveryProjectMember.kind == "manager"
        )
    ) == 1
    assert db.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.action == "delivery.project.created")
    ) == 1
    assert db.scalar(select(func.count()).select_from(IdempotencyRecord).where(IdempotencyRecord.key == "c1")) == 1


def test_a_mid_handler_failure_leaves_no_delivery_audit_or_idempotency_rows(env, monkeypatch):
    from backend.app.platform.delivery import tasks as delivery_tasks

    client, db, settings = env
    project = make_project(client, settings, "admin")
    add_member(client, settings, project["id"], user_id(db, "viewer"))
    before_audits = db.scalar(select(func.count()).select_from(AuditLog))

    def explode(*_args, **_kwargs):
        raise RuntimeError("synthetic mid-handler failure")

    # `tasks` imported the helper by name, so the route's own reference is the one to
    # replace; patching the defining module would not be seen.
    monkeypatch.setattr(delivery_tasks, "audit", explode)
    response = client.post(
        f"{PREFIX}/{project['id']}/tasks",
        json={"title": "Doomed", "weight": 2},
        headers=headers(settings, "admin", key="t1"),
    )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    db.rollback()
    db.expire_all()
    assert db.scalars(select(DeliveryTask)).all() == []
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before_audits
    assert db.scalar(select(func.count()).select_from(IdempotencyRecord).where(IdempotencyRecord.key == "t1")) == 0

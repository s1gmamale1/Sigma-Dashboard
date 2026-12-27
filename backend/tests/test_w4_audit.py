"""Every acceptance, scope change, membership change and repo-link write is audited —
and nothing is audited when the effect fails (§2.9)."""

import json

import pytest
from sqlalchemy import select

from backend.app.models import AuditLog, DeliveryScopeEvent
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    advance_to_in_review,
    data_of,
    env as env,
    headers,
    make_project,
    make_task,
    task_action,
    user_id,
)


def audits(db, action=None):
    stmt = select(AuditLog).order_by(AuditLog.id)
    if action is not None:
        stmt = stmt.where(AuditLog.action == action)
    return db.scalars(stmt).all()


@pytest.fixture
def project(env):
    client, db, settings = env
    created = make_project(client, settings, "admin")
    add_member(client, settings, created["id"], user_id(db, "viewer"))
    return client, db, settings, created["id"]


def test_every_audit_row_carries_the_actor_and_the_project(project):
    client, db, settings, pid = project
    db.expire_all()
    for row in audits(db):
        assert row.actor_user_id is not None
        assert row.project_id == pid
        assert row.actor == "admin"


def test_acceptance_writes_exactly_one_audit_row_with_before_and_after(project):
    client, db, settings, pid = project
    task = make_task(client, settings, pid, weight=3, assignee=user_id(db, "viewer"))
    submitted = advance_to_in_review(client, settings, pid, task, submitter="viewer")
    task_action(client, settings, pid, submitted, "accept", actor="admin")
    db.expire_all()
    rows = audits(db, "delivery.task.accepted")
    assert len(rows) == 1
    detail = json.loads(rows[0].detail_json)
    assert rows[0].resource == f"delivery_task:{task['id']}"
    assert detail["from_status"] == "in_review" and detail["to_status"] == "accepted"
    assert detail["submitted_by_user_id"] == user_id(db, "viewer")
    assert detail["accepted_by_user_id"] == user_id(db, "admin")
    assert detail["version_after"] == detail["version_before"] + 1


def test_a_failed_acceptance_writes_no_audit_row(project):
    client, db, settings, pid = project
    task = make_task(client, settings, pid, assignee=user_id(db, "viewer"))
    submitted = advance_to_in_review(client, settings, pid, task, submitter="admin")
    task_action(
        client, settings, pid, submitted, "accept",
        actor="admin", status_code=409, code="SELF_ACCEPTANCE_FORBIDDEN",
    )
    db.expire_all()
    assert audits(db, "delivery.task.accepted") == []


def test_scope_changes_write_one_audit_row_and_one_scope_event_each(project):
    client, db, settings, pid = project
    task = make_task(client, settings, pid, weight=4, assignee=user_id(db, "viewer"))
    committed = task_action(client, settings, pid, task, "commit", body={"reason": "In scope"})
    task_action(client, settings, pid, committed, "uncommit", body={"reason": "Descoped"})
    db.expire_all()
    assert len(audits(db, "delivery.scope.committed")) == 1
    assert len(audits(db, "delivery.scope.uncommitted")) == 1
    events = db.scalars(select(DeliveryScopeEvent).order_by(DeliveryScopeEvent.id)).all()
    assert [event.kind for event in events] == ["task_committed", "task_uncommitted"]
    assert [event.committed_weight_after for event in events] == [4, 0]
    assert events[1].reason == "Descoped"
    assert all(event.actor_user_id == user_id(db, "admin") for event in events)


def test_a_failed_scope_change_writes_neither_audit_nor_event(project):
    client, db, settings, pid = project
    task = make_task(client, settings, pid, assignee=user_id(db, "viewer"))
    task_action(client, settings, pid, task, "uncommit", body={"reason": "Never committed"},
                status_code=409, code="SCOPE_UNCHANGED")
    db.expire_all()
    assert audits(db, "delivery.scope.uncommitted") == []
    assert db.scalars(select(DeliveryScopeEvent)).all() == []


def test_reopen_and_weight_change_and_baseline_each_record_their_history(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    task = make_task(client, settings, pid, weight=2, assignee=viewer)
    reweighted = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"weight": 8},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )
    assert reweighted["weight"] == 8
    committed = task_action(client, settings, pid, reweighted, "commit")
    submitted = advance_to_in_review(client, settings, pid, committed, submitter="viewer")
    accepted = task_action(client, settings, pid, submitted, "accept", actor="admin")
    task_action(client, settings, pid, accepted, "reopen", body={"reason": "Found a bug"})
    row = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    data_of(
        client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={"reason": "Agreed"},
            headers=headers(settings, "admin", key="b1", if_match=row["version"]),
        ),
        201,
    )
    db.expire_all()
    for action in (
        "delivery.scope.weight_changed",
        "delivery.scope.committed",
        "delivery.task.reopened",
        "delivery.scope.baseline_set",
    ):
        assert len(audits(db, action)) == 1, action
    kinds = db.scalars(select(DeliveryScopeEvent.kind).order_by(DeliveryScopeEvent.id)).all()
    assert kinds == ["weight_changed", "task_committed", "reopened", "baseline_set"]


def test_membership_and_repo_link_writes_are_audited(project):
    client, db, settings, pid = project
    member = add_member(client, settings, pid, user_id(db, "manager2"), kind="manager", key="m2")
    client.patch(
        f"{PREFIX}/{pid}/members/{member['id']}",
        json={"kind": "member"},
        headers=headers(settings, "admin", if_match=member["version"]),
    )
    created = data_of(
        client.post(
            f"{PREFIX}/{pid}/repo-link",
            json={"provider": "github", "provider_repo_id": "R_1"},
            headers=headers(settings, "admin", key="r1"),
        ),
        201,
    )
    client.delete(
        f"{PREFIX}/{pid}/repo-link/{created['id']}",
        headers=headers(settings, "admin", if_match=created["version"]),
    )
    db.expire_all()
    for action in (
        "delivery.member.added",
        "delivery.member.updated",
        "delivery.repo_link.created",
        "delivery.repo_link.deleted",
    ):
        assert len(audits(db, action)) >= 1, action

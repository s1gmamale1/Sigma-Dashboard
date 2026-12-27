"""`DELETE /api/v1/users/{id}` against delivery history and membership (§2.0).

Users are hard-deleted and SQLite enforces no foreign keys, so `ON DELETE RESTRICT`
blocks nothing here; the refusal has to come from the application, inside the
serialized transaction, on both engines.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from backend.app.models import (
    AuditLog,
    DeliveryProjectMember,
    DeliveryScopeBaseline,
    DeliveryScopeEvent,
    DeliveryTask,
    IdempotencyRecord,
    User,
)
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    advance_to_in_review,
    data_of,
    env as env,
    envelope,
    file_env as file_env,
    headers,
    make_project,
    make_task,
    task_action,
    user_id,
)

USERS = "/api/v1/users"


def delete_user(client, settings, target_id, *, actor="admin"):
    return client.delete(f"{USERS}/{target_id}", headers=headers(settings, actor))


@pytest.fixture
def project(env):
    client, db, settings = env
    created = make_project(client, settings, "admin")
    add_member(client, settings, created["id"], user_id(db, "viewer"))
    return client, db, settings, created["id"]


def test_a_history_free_member_can_still_be_deleted_and_leaves_nothing_behind(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    # Give the account an idempotency receipt of its own to prove it is cleaned up.
    client.post(
        PREFIX, json={"slug": "denied", "name": "Denied"}, headers=headers(settings, "viewer", key="v1")
    )
    envelope(delete_user(client, settings, viewer), 200)
    db.expire_all()
    assert db.get(User, viewer) is None
    assert db.scalar(
        select(func.count()).select_from(DeliveryProjectMember).where(DeliveryProjectMember.user_id == viewer)
    ) == 0
    assert db.scalar(
        select(func.count()).select_from(IdempotencyRecord).where(IdempotencyRecord.user_id == viewer)
    ) == 0
    # `added_by_user_id` is a SET NULL reference, so the row survives with it nulled.
    assert db.scalar(
        select(func.count()).select_from(DeliveryProjectMember).where(
            DeliveryProjectMember.added_by_user_id == viewer
        )
    ) == 0


def test_the_audit_actor_reference_is_nulled_but_the_trail_survives(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    db.expire_all()
    before = db.scalar(select(func.count()).select_from(AuditLog))
    envelope(delete_user(client, settings, viewer), 200)
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(AuditLog)) >= before
    assert db.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.actor_user_id == viewer)
    ) == 0


@pytest.mark.parametrize(
    "reference",
    [
        "delivery_project.created_by_user_id",
        "delivery_task.assignee_user_id",
        "delivery_task.submitted_by_user_id",
        "delivery_task.accepted_by_user_id",
        "delivery_repo_link.reserved_by_user_id",
        "delivery_scope_baseline.created_by_user_id",
        "delivery_scope_event.actor_user_id",
    ],
)
def test_every_historical_reference_refuses_the_delete(env, reference):
    """The baseline creator is a required case, not an afterthought: it is the
    reference most easily forgotten."""
    client, db, settings = env
    target = "manager"
    pid = make_project(client, settings, "admin")["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="m1")
    add_member(client, settings, pid, user_id(db, "viewer"), key="m2")
    target_id = user_id(db, target)

    if reference == "delivery_project.created_by_user_id":
        make_project(client, settings, target, slug="owned", key="p2")
    elif reference == "delivery_task.assignee_user_id":
        make_task(client, settings, pid, title="Assigned", assignee=target_id, key="t1")
    elif reference == "delivery_task.submitted_by_user_id":
        task = make_task(client, settings, pid, title="Submitted", assignee=user_id(db, "viewer"), key="t1")
        advance_to_in_review(client, settings, pid, task, submitter=target)
    elif reference == "delivery_task.accepted_by_user_id":
        task = make_task(client, settings, pid, title="Accepted", assignee=user_id(db, "viewer"), key="t1")
        submitted = advance_to_in_review(client, settings, pid, task, submitter="viewer")
        task_action(client, settings, pid, submitted, "accept", actor=target)
    elif reference == "delivery_repo_link.reserved_by_user_id":
        data_of(
            client.post(
                f"{PREFIX}/{pid}/repo-link",
                json={"provider": "github", "provider_repo_id": "R_1"},
                headers=headers(settings, target, key="r1"),
            ),
            201,
        )
    elif reference == "delivery_scope_baseline.created_by_user_id":
        row = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
        data_of(
            client.post(
                f"{PREFIX}/{pid}/scope/baseline",
                json={},
                headers=headers(settings, target, key="b1", if_match=row["version"]),
            ),
            201,
        )
    else:  # delivery_scope_event.actor_user_id
        task = make_task(client, settings, pid, title="Committed", key="t1")
        task_action(client, settings, pid, task, "commit", actor=target)

    body = envelope(delete_user(client, settings, target_id), 409, code="USER_HAS_DELIVERY_HISTORY")
    assert reference in body["error"]["details"]["references"]
    db.expire_all()
    assert db.get(User, target_id) is not None


def test_deleting_a_projects_sole_manager_is_refused(env):
    client, db, settings = env
    # `manager2` creates the project, so they are its only manager — but a project the
    # account *created* is itself history, so use a project created by somebody else.
    pid = make_project(client, settings, "admin")["id"]
    member = add_member(client, settings, pid, user_id(db, "manager2"), kind="manager", key="m1")
    members = data_of(client.get(f"{PREFIX}/{pid}/members", headers=headers(settings, "admin")), 200)
    creator = next(item for item in members["items"] if item["user_id"] == user_id(db, "admin"))
    # Demote the creator so `manager2` is the only manager left.
    client.patch(
        f"{PREFIX}/{pid}/members/{creator['id']}",
        json={"kind": "member"},
        headers=headers(settings, "admin", if_match=creator["version"]),
    )
    body = envelope(delete_user(client, settings, user_id(db, "manager2")), 409, code="LAST_MANAGER")
    assert body["error"]["details"]["project_ids"] == [pid]
    db.expire_all()
    assert db.get(User, member["user_id"]) is not None


def test_a_reused_sqlite_id_inherits_nothing(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    envelope(delete_user(client, settings, viewer), 200)
    db.expire_all()
    # Re-insert at the same id: a reused id must not pick up the old membership.
    db.add(User(id=viewer, username="recycled", display_name="Recycled", role="viewer", password_hash="x" * 20))
    db.commit()
    assert db.scalar(
        select(func.count()).select_from(DeliveryProjectMember).where(DeliveryProjectMember.user_id == viewer)
    ) == 0
    detail = client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin"))
    assert detail.status_code == 200
    assert data_of(detail, 200)["counts"]["members"] == 1


def test_the_existing_refusals_are_unchanged(env):
    client, db, settings = env
    me = user_id(db, "admin")
    assert delete_user(client, settings, me).status_code == 400
    assert delete_user(client, settings, 999_999).status_code == 404


# --------------------------------------------------------------------------- #
# Races: the delete and the delivery write must never both commit.
# --------------------------------------------------------------------------- #


def _in_parallel(calls):
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [future.result() for future in [pool.submit(call) for call in calls]]


def _setup(client, settings, factory, *, member="viewer"):
    project = envelope(
        client.post(PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "admin", key="p1")),
        201,
    )["data"]
    with factory() as db:
        target = user_id(db, member)
    envelope(
        client.post(
            f"{PREFIX}/{project['id']}/members",
            json={"user_id": target, "kind": "member"},
            headers=headers(settings, "admin", key="m1"),
        ),
        201,
    )
    return project["id"], target


def test_deletion_racing_a_task_assignment(file_env):
    client, factory, settings = file_env
    pid, target = _setup(client, factory=factory, settings=settings)

    def remove():
        return client.delete(f"{USERS}/{target}", headers=headers(settings, "admin"))

    def assign():
        return client.post(
            f"{PREFIX}/{pid}/tasks",
            json={"title": "T", "weight": 1, "assignee_user_id": target},
            headers=headers(settings, "admin", key="t1"),
        )

    responses = _in_parallel([remove, assign])
    with factory() as db:
        exists = db.get(User, target) is not None
        assigned = db.scalar(
            select(func.count()).select_from(DeliveryTask).where(DeliveryTask.assignee_user_id == target)
        )
    # Either the account is gone and holds no task, or it survived to hold one.
    assert (exists, assigned) in ((False, 0), (True, 1)), [r.text for r in responses]


def test_deletion_racing_a_membership_creation_on_an_unlocked_project(file_env):
    """A membership created on a project that was not in the locked set must be
    *detected* — the transaction retries rather than proceeding on a stale set."""
    client, factory, settings = file_env
    pid, target = _setup(client, factory=factory, settings=settings)
    other = envelope(
        client.post(PREFIX, json={"slug": "beta", "name": "Beta"}, headers=headers(settings, "admin", key="p2")),
        201,
    )["data"]

    def remove():
        return client.delete(f"{USERS}/{target}", headers=headers(settings, "admin"))

    def enroll():
        return client.post(
            f"{PREFIX}/{other['id']}/members",
            json={"user_id": target, "kind": "member"},
            headers=headers(settings, "admin", key="m2"),
        )

    responses = _in_parallel([remove, enroll])
    with factory() as db:
        exists = db.get(User, target) is not None
        memberships = db.scalar(
            select(func.count()).select_from(DeliveryProjectMember).where(
                DeliveryProjectMember.user_id == target
            )
        )
    # A deleted account must never keep a membership row behind.
    assert exists or memberships == 0, [r.text for r in responses]


def test_deletion_racing_history_creation(file_env):
    client, factory, settings = file_env
    pid, target = _setup(client, factory=factory, settings=settings)
    task = envelope(
        client.post(
            f"{PREFIX}/{pid}/tasks", json={"title": "T", "weight": 1},
            headers=headers(settings, "admin", key="t1"),
        ),
        201,
    )["data"]

    def remove():
        return client.delete(f"{USERS}/{target}", headers=headers(settings, "admin"))

    def make_history():
        return client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/commit",
            json={},
            headers=headers(settings, target, if_match=task["version"]),
        )

    responses = _in_parallel([remove, make_history])
    with factory() as db:
        exists = db.get(User, target) is not None
        events = db.scalar(
            select(func.count()).select_from(DeliveryScopeEvent).where(
                DeliveryScopeEvent.actor_user_id == target
            )
        )
        baselines = db.scalar(
            select(func.count()).select_from(DeliveryScopeBaseline).where(
                DeliveryScopeBaseline.created_by_user_id == target
            )
        )
    # No history row may ever name an account that no longer exists.
    assert exists or (events == 0 and baselines == 0), [r.text for r in responses]

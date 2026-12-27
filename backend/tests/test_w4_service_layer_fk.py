"""Every §3.5 check fires **on SQLite**, where no foreign key is enforced at all.

Each case is asserted through the API's own coded response, never through an
`IntegrityError`: a test that only proves PostgreSQL rejects the row proves nothing
about the engine the check actually has to carry.
"""

import pytest
from sqlalchemy import select

from backend.app.models import DeliveryMilestone, DeliveryTask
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


@pytest.fixture
def two_projects(env):
    client, db, settings = env
    first = make_project(client, settings, "admin", slug="alpha")["id"]
    second = make_project(client, settings, "admin", slug="beta")["id"]
    add_member(client, settings, first, user_id(db, "viewer"))
    return client, db, settings, first, second


def milestone(client, settings, pid, title, *, key):
    return data_of(
        client.post(f"{PREFIX}/{pid}/milestones", json={"title": title}, headers=headers(settings, "admin", key=key)),
        201,
    )


def test_a_cross_project_milestone_id_is_a_generic_404_on_task_create(two_projects):
    client, db, settings, first, second = two_projects
    foreign = milestone(client, settings, second, "Elsewhere", key="ms1")
    response = client.post(
        f"{PREFIX}/{first}/tasks",
        json={"title": "Task", "weight": 1, "milestone_id": foreign["id"]},
        headers=headers(settings, "admin", key="t1"),
    )
    # A foreign milestone id must not confirm that it exists.
    envelope(response, 404)
    assert db.scalars(select(DeliveryTask)).all() == []


def test_a_cross_project_milestone_id_is_a_generic_404_on_task_patch(two_projects):
    client, _, settings, first, second = two_projects
    foreign = milestone(client, settings, second, "Elsewhere", key="ms1")
    task = make_task(client, settings, first, title="Task")
    response = client.patch(
        f"{PREFIX}/{first}/tasks/{task['id']}",
        json={"milestone_id": foreign["id"]},
        headers=headers(settings, "admin", if_match=task["version"]),
    )
    envelope(response, 404)


def test_a_non_empty_milestone_cannot_be_deleted(two_projects):
    client, db, settings, first, _ = two_projects
    held = milestone(client, settings, first, "Cutover", key="ms1")
    make_task(client, settings, first, title="Task", milestone_id=held["id"])
    response = client.delete(
        f"{PREFIX}/{first}/milestones/{held['id']}",
        headers=headers(settings, "admin", if_match=held["version"]),
    )
    envelope(response, 409, code="MILESTONE_NOT_EMPTY")
    assert db.get(DeliveryMilestone, held["id"]) is not None


def test_an_unknown_or_inactive_assignee_is_a_generic_404(two_projects):
    client, db, settings, first, _ = two_projects
    for target in (999_999, user_id(db, "inactive")):
        response = client.post(
            f"{PREFIX}/{first}/tasks",
            json={"title": "Task", "weight": 1, "assignee_user_id": target},
            headers=headers(settings, "admin", key=f"t-{target}"),
        )
        envelope(response, 404)


def test_a_non_member_assignee_is_refused_with_assignee_not_member(two_projects):
    client, db, settings, first, _ = two_projects
    response = client.post(
        f"{PREFIX}/{first}/tasks",
        json={"title": "Task", "weight": 1, "assignee_user_id": user_id(db, "viewer2")},
        headers=headers(settings, "admin", key="t1"),
    )
    body = envelope(response, 409, code="ASSIGNEE_NOT_MEMBER")
    assert body["error"]["details"]["user_id"] == user_id(db, "viewer2")
    # Adding them first makes the same request succeed.
    add_member(client, settings, first, user_id(db, "viewer2"), key="m2")
    make_task(client, settings, first, title="Task", assignee=user_id(db, "viewer2"), key="t2")


def test_a_member_holding_tasks_cannot_be_removed(two_projects):
    client, db, settings, first, _ = two_projects
    viewer = user_id(db, "viewer")
    make_task(client, settings, first, title="Task", assignee=viewer)
    members = data_of(client.get(f"{PREFIX}/{first}/members", headers=headers(settings, "admin")), 200)
    row = next(item for item in members["items"] if item["user_id"] == viewer)
    response = client.delete(
        f"{PREFIX}/{first}/members/{row['id']}", headers=headers(settings, "admin", if_match=row["version"])
    )
    body = envelope(response, 409, code="MEMBER_HAS_TASKS")
    assert body["error"]["details"]["tasks"] == 1


def test_a_task_from_another_project_is_a_generic_404_on_every_route(two_projects):
    client, _, settings, first, second = two_projects
    foreign = make_task(client, settings, second, title="Elsewhere")
    envelope(
        client.get(f"{PREFIX}/{first}/tasks/{foreign['id']}", headers=headers(settings, "admin")), 404
    )
    # Each route's own body shape, so a 422 cannot be mistaken for the 404 under test.
    bodies = {
        "submit": {"note": ""},
        "accept": {"note": ""},
        "reopen": {"reason": "x"},
        "commit": {},
        "uncommit": {"reason": "x"},
    }
    for action, body in bodies.items():
        response = client.post(
            f"{PREFIX}/{first}/tasks/{foreign['id']}/{action}",
            json=body,
            headers=headers(settings, "admin", if_match=foreign["version"]),
        )
        assert response.status_code == 404, action


def test_weight_is_validated_before_the_database_sees_it(two_projects):
    client, _, settings, first, _ = two_projects
    for weight in (0, -1, 1001):
        response = client.post(
            f"{PREFIX}/{first}/tasks",
            json={"title": "Task", "weight": weight},
            headers=headers(settings, "admin", key=f"t{weight}"),
        )
        envelope(response, 422, code="WEIGHT_INVALID")


def test_a_committed_tasks_weight_is_immutable(two_projects):
    client, _, settings, first, _ = two_projects
    task = make_task(client, settings, first, weight=3, title="Task")
    committed = data_of(
        client.post(
            f"{PREFIX}/{first}/tasks/{task['id']}/commit",
            json={},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )
    response = client.patch(
        f"{PREFIX}/{first}/tasks/{task['id']}",
        json={"weight": 9},
        headers=headers(settings, "admin", if_match=committed["version"]),
    )
    envelope(response, 409, code="WEIGHT_IMMUTABLE")


def test_an_accepted_task_cannot_be_uncommitted(two_projects):
    from backend.tests._w4_helpers import advance_to_in_review, task_action

    client, db, settings, first, _ = two_projects
    task = make_task(client, settings, first, weight=2, assignee=user_id(db, "viewer"))
    committed = task_action(client, settings, first, task, "commit")
    submitted = advance_to_in_review(client, settings, first, committed, submitter="viewer")
    accepted = task_action(client, settings, first, submitted, "accept", actor="admin")
    task_action(
        client, settings, first, accepted, "uncommit",
        body={"reason": "Descope"}, status_code=409, code="CANNOT_UNCOMMIT_ACCEPTED",
    )

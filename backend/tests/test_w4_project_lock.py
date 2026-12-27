"""The project-wide invariants that only the §3.0 write lock protects.

Row-level `version` checks protect one row. These invariants read an aggregate over
*sibling* rows, so without the lock two transactions each see a valid precondition
and both commit. Every test here runs against the file-backed (or PostgreSQL)
database, because that is the only place the lock is real.
"""

from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from backend.app.main import create_app
from backend.app.models import (
    DeliveryMilestone,
    DeliveryProjectMember,
    DeliveryScopeBaseline,
    DeliveryScopeEvent,
    DeliveryTask,
)
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    envelope,
    file_env as file_env,
    headers,
    user_id,
)


def _in_parallel(calls):
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [future.result() for future in [pool.submit(call) for call in calls]]


def _project(client, settings, slug="alpha"):
    return envelope(
        client.post(PREFIX, json={"slug": slug, "name": slug.title()}, headers=headers(settings, "admin", key=slug)),
        201,
    )["data"]


def _member(client, settings, pid, target, *, kind="member", key):
    return envelope(
        client.post(
            f"{PREFIX}/{pid}/members", json={"user_id": target, "kind": kind},
            headers=headers(settings, "admin", key=key),
        ),
        201,
    )["data"]


def _task(client, settings, pid, *, title="T", weight=1, assignee=None, milestone_id=None, key="t"):
    body = {"title": title, "weight": weight}
    if assignee is not None:
        body["assignee_user_id"] = assignee
    if milestone_id is not None:
        body["milestone_id"] = milestone_id
    return envelope(
        client.post(f"{PREFIX}/{pid}/tasks", json=body, headers=headers(settings, "admin", key=key)), 201
    )["data"]


def test_concurrent_demote_and_remove_cannot_strip_the_last_manager(file_env):
    client, factory, settings = file_env
    project = _project(client, settings)
    pid = project["id"]
    with factory() as db:
        manager2 = user_id(db, "manager2")
        creator = user_id(db, "admin")
    second = _member(client, settings, pid, manager2, kind="manager", key="m2")
    members = envelope(client.get(f"{PREFIX}/{pid}/members", headers=headers(settings, "admin")), 200)["data"]
    first = next(item for item in members["items"] if item["user_id"] == creator)

    def demote(member):
        return lambda: client.patch(
            f"{PREFIX}/{pid}/members/{member['id']}",
            json={"kind": "member"},
            headers=headers(settings, "admin", if_match=member["version"]),
        )

    responses = _in_parallel([demote(first), demote(second)])
    codes = sorted(response.status_code for response in responses)
    # One demotion lands; the other is refused by the re-counted guard.
    assert codes == [200, 409], [r.text for r in responses]
    assert any(r.json().get("error", {}).get("code") == "LAST_MANAGER" for r in responses if r.status_code == 409)
    with factory() as db:
        managers = db.scalar(
            select(func.count()).select_from(DeliveryProjectMember).where(
                DeliveryProjectMember.project_id == pid, DeliveryProjectMember.kind == "manager"
            )
        )
        assert managers == 1


def test_a_member_removal_racing_an_assignment_to_that_member_cannot_both_commit(file_env):
    client, factory, settings = file_env
    project = _project(client, settings)
    pid = project["id"]
    with factory() as db:
        viewer = user_id(db, "viewer")
    member = _member(client, settings, pid, viewer, key="m1")

    def remove():
        return client.delete(
            f"{PREFIX}/{pid}/members/{member['id']}",
            headers=headers(settings, "admin", if_match=member["version"]),
        )

    def assign():
        return client.post(
            f"{PREFIX}/{pid}/tasks",
            json={"title": "T", "weight": 1, "assignee_user_id": viewer},
            headers=headers(settings, "admin", key="t1"),
        )

    responses = _in_parallel([remove, assign])
    with factory() as db:
        still_member = db.scalar(
            select(func.count()).select_from(DeliveryProjectMember).where(
                DeliveryProjectMember.project_id == pid, DeliveryProjectMember.user_id == viewer
            )
        )
        assigned = db.scalar(
            select(func.count()).select_from(DeliveryTask).where(DeliveryTask.assignee_user_id == viewer)
        )
    # Either the removal won (no membership, no task) or the assignment won (both
    # present and the removal was refused). Never a task assigned to a non-member.
    assert (still_member, assigned) in ((0, 0), (1, 1)), [r.text for r in responses]
    if assigned == 1:
        assert any(r.status_code == 409 for r in responses)


def test_a_milestone_delete_racing_a_task_create_into_it_cannot_both_commit(file_env):
    client, factory, settings = file_env
    project = _project(client, settings)
    pid = project["id"]
    milestone = envelope(
        client.post(f"{PREFIX}/{pid}/milestones", json={"title": "M"}, headers=headers(settings, "admin", key="ms1")),
        201,
    )["data"]

    def delete_milestone():
        return client.delete(
            f"{PREFIX}/{pid}/milestones/{milestone['id']}",
            headers=headers(settings, "admin", if_match=milestone["version"]),
        )

    def create_task():
        return client.post(
            f"{PREFIX}/{pid}/tasks",
            json={"title": "T", "weight": 1, "milestone_id": milestone["id"]},
            headers=headers(settings, "admin", key="t1"),
        )

    responses = _in_parallel([delete_milestone, create_task])
    with factory() as db:
        survives = db.get(DeliveryMilestone, milestone["id"]) is not None
        orphans = db.scalar(
            select(func.count()).select_from(DeliveryTask).where(
                DeliveryTask.milestone_id == milestone["id"]
            )
        )
    # No task may ever reference a milestone that is gone.
    assert survives or orphans == 0, [r.text for r in responses]


def test_concurrent_commits_produce_strictly_increasing_committed_weight_after(file_env):
    client, factory, settings = file_env
    project = _project(client, settings)
    pid = project["id"]
    tasks = [_task(client, settings, pid, title=f"T{index}", weight=index + 1, key=f"t{index}") for index in range(4)]

    def commit(task):
        return lambda: client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/commit",
            json={},
            headers=headers(settings, "admin", if_match=task["version"]),
        )

    responses = _in_parallel([commit(task) for task in tasks])
    assert all(response.status_code == 200 for response in responses), [r.text for r in responses]
    with factory() as db:
        running = db.scalars(
            select(DeliveryScopeEvent.committed_weight_after)
            .where(DeliveryScopeEvent.project_id == pid, DeliveryScopeEvent.kind == "task_committed")
            .order_by(DeliveryScopeEvent.id)
        ).all()
    # The lock serializes the aggregate read, so no two events can report the same
    # denominator and the final one is the true total.
    assert len(running) == len(tasks)
    assert running == sorted(running) and len(set(running)) == len(running)
    assert running[-1] == sum(index + 1 for index in range(len(tasks)))


def test_two_concurrent_baselines_produce_one_row_and_one_refusal(file_env):
    client, factory, settings = file_env
    project = _project(client, settings)
    pid = project["id"]
    task = _task(client, settings, pid, weight=3, key="t1")
    committed = envelope(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/commit", json={},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )["data"]
    assert committed["committed"] is True
    row = envelope(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)["data"]

    def baseline(key):
        return lambda: client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={},
            headers=headers(settings, "admin", key=key, if_match=row["version"]),
        )

    responses = _in_parallel([baseline("b1"), baseline("b2")])
    codes = sorted(response.status_code for response in responses)
    assert codes[0] == 201 and codes[1] in (409, 412), [r.text for r in responses]
    with factory() as db:
        assert db.scalar(
            select(func.count()).select_from(DeliveryScopeBaseline).where(
                DeliveryScopeBaseline.project_id == pid
            )
        ) == 1


def test_write_seq_never_appears_in_any_response_or_in_the_openapi_schema(file_env):
    client, factory, settings = file_env
    project = _project(client, settings)
    pid = project["id"]
    _member(client, settings, pid, user_id_of(factory, "viewer"), key="m1")
    task = _task(client, settings, pid, key="t1")
    paths = (
        PREFIX,
        f"{PREFIX}/{pid}",
        f"{PREFIX}/{pid}/members",
        f"{PREFIX}/{pid}/milestones",
        f"{PREFIX}/{pid}/tasks",
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        f"{PREFIX}/{pid}/progress",
        f"{PREFIX}/{pid}/activity",
    )
    for path in paths:
        response = client.get(path, headers=headers(settings, "admin"))
        assert response.status_code == 200, path
        assert "write_seq" not in response.text, path
    # The lock is not a concurrency token, so it is not part of the published contract.
    schema = create_app().openapi()
    assert "write_seq" not in str(schema)


def user_id_of(factory, username):
    with factory() as db:
        return user_id(db, username)

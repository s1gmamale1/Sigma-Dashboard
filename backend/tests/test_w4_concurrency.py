"""§3.1–§3.2 under real concurrency, on a file-backed database.

The `file_env` fixture gives every request its own session on a shared file-backed
SQLite database — or on PostgreSQL when `SIGMA_TEST_PG_URL` is set, through the same
`requires_pg`-style split the repo already uses. An in-memory SQLite database cannot
show contention: there is nothing for a second connection to contend with.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from backend.app.models import AuditLog, DeliveryProject, DeliveryProjectMember, DeliveryTask
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    envelope,
    file_env as file_env,
    headers,
    user_id,
)


def _create_project(client, settings, slug="alpha", *, key="c1", actor="admin"):
    response = client.post(
        PREFIX, json={"slug": slug, "name": slug.title()}, headers=headers(settings, actor, key=key)
    )
    return envelope(response, 201)["data"]


def _in_parallel(calls):
    """Fire two requests at once and return both responses, in submission order."""
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        futures = [pool.submit(call) for call in calls]
        return [future.result() for future in futures]


def test_stale_missing_and_malformed_if_match(file_env):
    client, factory, settings = file_env
    project = _create_project(client, settings)
    path = f"{PREFIX}/{project['id']}"
    envelope(client.patch(path, json={"name": "A"}, headers=headers(settings, "admin")), 428,
             code="IF_MATCH_REQUIRED")
    for raw in ("*", '"*"', 'W/"1"', "abc"):
        sent = headers(settings, "admin")
        sent["If-Match"] = raw
        envelope(client.patch(path, json={"name": "A"}, headers=sent), 400, code="IF_MATCH_INVALID")
    envelope(
        client.patch(path, json={"name": "A"}, headers=headers(settings, "admin", if_match=99)),
        412,
        code="VERSION_CONFLICT",
    )


def test_two_concurrent_accepts_leave_one_acceptance_and_one_audit_row(file_env):
    client, factory, settings = file_env
    with factory() as db:
        viewer = user_id(db, "viewer")
        admin2 = user_id(db, "admin2")
    project = _create_project(client, settings)
    pid = project["id"]
    client.post(
        f"{PREFIX}/{pid}/members", json={"user_id": viewer, "kind": "member"},
        headers=headers(settings, "admin", key="m1"),
    )
    task = envelope(
        client.post(
            f"{PREFIX}/{pid}/tasks", json={"title": "T", "weight": 2, "assignee_user_id": viewer},
            headers=headers(settings, "admin", key="t1"),
        ),
        201,
    )["data"]
    moved = envelope(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}", json={"status": "in_progress"},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )["data"]
    submitted = envelope(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/submit", json={},
            headers=headers(settings, "viewer", if_match=moved["version"]),
        ),
        200,
    )["data"]

    version = submitted["version"]

    def accept(actor):
        return lambda: client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/accept",
            json={},
            headers=headers(settings, actor, if_match=version),
        )

    responses = _in_parallel([accept("admin"), accept("admin2")])
    codes = sorted(response.status_code for response in responses)
    # Exactly one winner; the loser is a version conflict or a state conflict, never two.
    assert codes[0] == 200 and codes[1] in (409, 412), [r.text for r in responses]
    with factory() as db:
        row = db.get(DeliveryTask, task["id"])
        assert row.status == "accepted"
        assert row.accepted_by_user_id in (user_id(db, "admin"), admin2)
        assert db.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action == "delivery.task.accepted")
        ) == 1


def test_two_concurrent_creates_with_one_key_produce_one_effect(file_env):
    client, factory, settings = file_env

    def create():
        return client.post(
            PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "admin", key="same")
        )

    responses = _in_parallel([create, create])
    assert [response.status_code for response in responses] == [201, 201], [r.text for r in responses]
    replayed = [response.headers.get("Idempotency-Replayed") for response in responses]
    assert sorted(filter(None, replayed)) == ["true"]
    bodies = [response.json()["data"] for response in responses]
    assert bodies[0] == bodies[1]
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(DeliveryProject)) == 1


def test_a_duplicate_create_that_trips_slug_taken_replays_instead_of_409(file_env):
    """A retry of a request that already succeeded must never surface as a conflict
    just because the conflict surfaced on a different constraint (§3.2)."""
    client, factory, settings = file_env
    first = _create_project(client, settings, key="same")
    response = client.post(
        PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "admin", key="same")
    )
    assert response.status_code == 201, response.text
    assert response.headers["Idempotency-Replayed"] == "true"
    assert response.json()["data"] == first
    # Without the key, the same duplicate is the real conflict.
    envelope(
        client.post(PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "admin", key="other")),
        409,
        code="SLUG_TAKEN",
    )


def test_a_duplicate_add_member_that_trips_already_member_replays(file_env):
    client, factory, settings = file_env
    project = _create_project(client, settings)
    with factory() as db:
        viewer = user_id(db, "viewer")
    path = f"{PREFIX}/{project['id']}/members"
    first = envelope(
        client.post(path, json={"user_id": viewer, "kind": "member"}, headers=headers(settings, "admin", key="m1")),
        201,
    )["data"]
    again = client.post(
        path, json={"user_id": viewer, "kind": "member"}, headers=headers(settings, "admin", key="m1")
    )
    assert again.status_code == 201 and again.headers["Idempotency-Replayed"] == "true"
    assert again.json()["data"] == first
    envelope(
        client.post(path, json={"user_id": viewer, "kind": "member"}, headers=headers(settings, "admin", key="m2")),
        409,
        code="ALREADY_MEMBER",
    )


def test_a_duplicate_update_that_loses_the_version_race_replays(file_env):
    client, factory, settings = file_env
    project = _create_project(client, settings)
    path = f"{PREFIX}/{project['id']}"
    first = envelope(
        client.patch(path, json={"name": "Renamed"}, headers=headers(settings, "admin", key="p1", if_match=1)),
        200,
    )["data"]
    # The retry still holds version 1 — legitimately stale. Replay beats 412.
    again = client.patch(
        path, json={"name": "Renamed"}, headers=headers(settings, "admin", key="p1", if_match=1)
    )
    assert again.status_code == 200 and again.headers["Idempotency-Replayed"] == "true"
    assert again.json()["data"] == first
    # A *different* body under the same key is still a reuse refusal.
    envelope(
        client.patch(path, json={"name": "Other"}, headers=headers(settings, "admin", key="p1", if_match=1)),
        409,
        code="IDEMPOTENCY_KEY_REUSED",
    )


def test_two_concurrent_adds_of_the_same_member_commit_once(file_env):
    client, factory, settings = file_env
    project = _create_project(client, settings)
    with factory() as db:
        viewer = user_id(db, "viewer")
    path = f"{PREFIX}/{project['id']}/members"

    def add(key):
        return lambda: client.post(
            path, json={"user_id": viewer, "kind": "member"}, headers=headers(settings, "admin", key=key)
        )

    responses = _in_parallel([add("a"), add("b")])
    codes = sorted(response.status_code for response in responses)
    assert codes == [201, 409], [r.text for r in responses]
    with factory() as db:
        assert db.scalar(
            select(func.count()).select_from(DeliveryProjectMember).where(
                DeliveryProjectMember.user_id == viewer
            )
        ) == 1

"""Acceptance is human and never self (§3.3, §4.3 rules 1–5)."""

import pytest
from sqlalchemy import select

from backend.app.models import DeliveryTask
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    advance_to_in_review,
    data_of,
    env as env,
    headers,
    make_project,
    make_task,
    patch_task,
    task_action,
    user_id,
)


@pytest.fixture
def reviewable(env):
    """A project with two managers, one viewer member, and one submitted task."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager")
    add_member(client, settings, pid, user_id(db, "manager2"), kind="manager", key="m2")
    add_member(client, settings, pid, user_id(db, "viewer"), key="m3")
    task = make_task(client, settings, pid, weight=5, assignee=user_id(db, "viewer"))
    return client, db, settings, pid, task


@pytest.mark.parametrize("submitter", ["admin", "manager"])
def test_self_acceptance_is_refused_for_admin_and_for_a_project_manager(reviewable, submitter):
    client, db, settings, pid, task = reviewable
    submitted = advance_to_in_review(client, settings, pid, task, submitter=submitter)
    assert submitted["submitted_by_user_id"] == user_id(db, submitter)
    task_action(
        client, settings, pid, submitted, "accept",
        actor=submitter, status_code=409, code="SELF_ACCEPTANCE_FORBIDDEN",
    )
    db.expire_all()
    row = db.get(DeliveryTask, task["id"])
    assert row.status == "in_review" and row.accepted_by_user_id is None and row.accepted_at is None


def test_a_different_manager_and_a_different_admin_can_accept(reviewable):
    client, db, settings, pid, task = reviewable
    submitted = advance_to_in_review(client, settings, pid, task, submitter="viewer")
    accepted = task_action(client, settings, pid, submitted, "accept", actor="manager")
    assert accepted["status"] == "accepted"
    assert accepted["accepted_by_user_id"] == user_id(db, "manager")
    assert accepted["accepted_at"] is not None
    assert accepted["accepted_by_user_id"] != accepted["submitted_by_user_id"]

    # And a *different* Global Admin can accept another submission the same way.
    second = make_task(client, settings, pid, title="Second", assignee=user_id(db, "viewer"), key="t2")
    submitted2 = advance_to_in_review(client, settings, pid, second, submitter="manager")
    accepted2 = task_action(client, settings, pid, submitted2, "accept", actor="admin2")
    assert accepted2["accepted_by_user_id"] == user_id(db, "admin2")


def test_an_assignee_can_submit_but_never_accept(reviewable):
    client, db, settings, pid, task = reviewable
    submitted = advance_to_in_review(client, settings, pid, task, submitter="viewer")
    assert submitted["status"] == "in_review"
    # A `viewer` has no area write at all, so accept is the area's generic 404.
    response = client.post(
        f"{PREFIX}/{pid}/tasks/{task['id']}/accept",
        json={},
        headers=headers(settings, "viewer", if_match=submitted["version"]),
    )
    assert response.status_code == 404, response.text


def test_after_a_reopen_the_first_submitter_may_accept_the_new_submission(reviewable):
    client, db, settings, pid, task = reviewable
    submitted = advance_to_in_review(client, settings, pid, task, submitter="manager")
    reopened = task_action(
        client, settings, pid, submitted, "reopen", actor="admin", body={"reason": "Needs rework"}
    )
    # The reopen clears the submitter, so the next submitter is the one who is barred.
    assert reopened["submitted_by_user_id"] is None and reopened["status"] == "in_progress"
    assert reopened["reopen_count"] == 1
    resubmitted = task_action(client, settings, pid, reopened, "submit", actor="viewer")
    accepted = task_action(client, settings, pid, resubmitted, "accept", actor="manager")
    assert accepted["status"] == "accepted"
    assert accepted["accepted_by_user_id"] == user_id(db, "manager")


def test_submission_is_only_allowed_from_in_progress(reviewable):
    client, _, settings, pid, task = reviewable
    # There is no `todo → in_review` edge.
    task_action(client, settings, pid, task, "submit", actor="viewer", status_code=409, code="INVALID_TRANSITION")
    submitted = advance_to_in_review(client, settings, pid, task, submitter="viewer")
    task_action(
        client, settings, pid, submitted, "submit",
        actor="viewer", status_code=409, code="INVALID_TRANSITION",
    )


def test_accepting_a_task_that_is_not_in_review_is_task_not_in_review(reviewable):
    client, _, settings, pid, task = reviewable
    task_action(client, settings, pid, task, "accept", status_code=409, code="TASK_NOT_IN_REVIEW")


def test_the_db_check_refuses_a_self_accepted_row_when_the_predicate_is_bypassed(reviewable):
    """`ck_delivery_task_no_self_accept` is the second line of defence: a future code
    path that forgot the predicate still cannot commit a self-accepted row."""
    from sqlalchemy.exc import IntegrityError

    client, db, settings, pid, task = reviewable
    submitted = advance_to_in_review(client, settings, pid, task, submitter="manager")
    actor = submitted["submitted_by_user_id"]
    db.expire_all()
    with pytest.raises(IntegrityError):
        db.execute(
            DeliveryTask.__table__.update()
            .where(DeliveryTask.id == task["id"])
            .values(status="accepted", accepted_by_user_id=actor, accepted_at=db.scalar(select(DeliveryTask.submitted_at).where(DeliveryTask.id == task["id"])))
        )
        db.flush()
    db.rollback()


# --------------------------------------------------------------------------- #
# The assignee-limited field set (§4.3): one route, two field sets.
# --------------------------------------------------------------------------- #


def test_a_member_authority_assignee_may_patch_description_and_park_the_task(reviewable):
    client, db, settings, pid, task = reviewable
    updated = patch_task(
        client, settings, pid, task, {"description": "Started looking", "status": "in_progress"},
        actor="viewer",
    )
    assert updated["description"] == "Started looking" and updated["status"] == "in_progress"
    parked = patch_task(client, settings, pid, updated, {"status": "todo"}, actor="viewer")
    assert parked["status"] == "todo"


@pytest.mark.parametrize(
    "field_body",
    [
        {"title": "Renamed"},
        {"weight": 9},
        {"milestone_id": None},
        {"assignee_user_id": None},
        {"description": "ok", "weight": 2},
    ],
)
def test_a_manager_only_field_from_an_assignee_is_422_and_names_the_fields(reviewable, field_body):
    client, db, settings, pid, task = reviewable
    body = patch_task(
        client, settings, pid, task, field_body,
        actor="viewer", status_code=422, code="FIELD_NOT_PERMITTED",
    )
    assert body is None  # the envelope's `data` on any error
    db.expire_all()
    row = db.get(DeliveryTask, task["id"])
    assert row.title == "Task" and row.weight == 5 and row.version == 1


def test_the_422_lists_exactly_the_offending_fields(reviewable):
    client, _, settings, pid, task = reviewable
    response = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "ok", "title": "Renamed", "weight": 3},
        headers=headers(settings, "viewer", if_match=task["version"]),
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "FIELD_NOT_PERMITTED"
    # Named, never silently dropped — and `description` is not among them.
    assert error["details"]["fields"] == ["title", "weight"]


def test_a_member_who_is_not_the_assignee_gets_the_generic_404(reviewable):
    client, db, settings, pid, task = reviewable
    add_member(client, settings, pid, user_id(db, "viewer2"), key="m4")
    # Non-assignment is an existence-style refusal: it discloses nothing about state.
    patch_task(
        client, settings, pid, task, {"description": "Not mine"}, actor="viewer2", status_code=404
    )


def test_a_manager_as_member_is_assignee_limited_on_the_same_route(reviewable):
    """Assignee-limited updates apply to *any* member-authority actor, not only to
    `viewer` accounts: project authority comes from the assignment (§4.3)."""
    client, db, settings, pid, task = reviewable
    manager_member = user_id(db, "viewer2")  # a `viewer` member, for the 404 half
    assert manager_member is not None
    reassigned = patch_task(
        client, settings, pid, task, {"assignee_user_id": user_id(db, "manager2")}, actor="admin"
    )
    # `manager2` holds `kind='manager'`, so demote the row to plain membership first.
    members = data_of(client.get(f"{PREFIX}/{pid}/members", headers=headers(settings, "admin")), 200)
    row = next(item for item in members["items"] if item["user_id"] == user_id(db, "manager2"))
    client.patch(
        f"{PREFIX}/{pid}/members/{row['id']}",
        json={"kind": "member"},
        headers=headers(settings, "admin", if_match=row["version"]),
    )
    limited = patch_task(client, settings, pid, reassigned, {"description": "Mine now"}, actor="manager2")
    assert limited["description"] == "Mine now"
    patch_task(
        client, settings, pid, limited, {"weight": 7},
        actor="manager2", status_code=422, code="FIELD_NOT_PERMITTED",
    )

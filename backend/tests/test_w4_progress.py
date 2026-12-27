"""The seven §6 progress invariants, plus a randomized command sequence."""

import random

import pytest

from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    advance_to_in_review,
    data_of,
    env as env,
    headers,
    make_project,
    make_task,
    progress_of,
    task_action,
    user_id,
)


@pytest.fixture
def project(env):
    client, db, settings = env
    created = make_project(client, settings, "admin")
    add_member(client, settings, created["id"], user_id(db, "viewer"))
    return client, db, settings, created["id"]


def accept(client, settings, pid, task, *, submitter="viewer"):
    submitted = advance_to_in_review(client, settings, pid, task, submitter=submitter)
    return task_action(client, settings, pid, submitted, "accept", actor="admin")


def commit(client, settings, pid, task):
    return task_action(client, settings, pid, task, "commit")


def test_empty_scope_is_not_complete(project):
    client, _, settings, pid = project
    progress = progress_of(client, settings, pid)
    assert progress["ratio"] == {"numerator": 0, "denominator": 0}
    assert progress["complete"] is False
    assert progress["committed_task_count"] == 0
    assert progress["baseline"] is None and progress["original_baseline"] is None
    assert progress["scope_delta"] is None


def test_uncommitted_work_is_visible_without_being_counted(project):
    client, db, settings, pid = project
    make_task(client, settings, pid, weight=7, assignee=user_id(db, "viewer"))
    progress = progress_of(client, settings, pid)
    assert progress["uncommitted"] == {"task_count": 1, "weight": 7}
    assert progress["ratio"] == {"numerator": 0, "denominator": 0}
    assert progress["complete"] is False


def test_an_accepted_uncommitted_task_still_moves_nothing(project):
    client, db, settings, pid = project
    task = make_task(client, settings, pid, weight=7, assignee=user_id(db, "viewer"))
    accept(client, settings, pid, task)
    progress = progress_of(client, settings, pid)
    assert progress["ratio"] == {"numerator": 0, "denominator": 0}
    assert progress["complete"] is False
    assert progress["uncommitted"] == {"task_count": 1, "weight": 7}


def test_never_complete_while_any_committed_unit_is_unaccepted(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    heavy = make_task(client, settings, pid, weight=999, title="Heavy", assignee=viewer)
    light = make_task(client, settings, pid, weight=1, title="Light", assignee=viewer, key="t2")
    commit(client, settings, pid, heavy)
    commit(client, settings, pid, light)
    accepted = accept(client, settings, pid, data_of(
        client.get(f"{PREFIX}/{pid}/tasks/{heavy['id']}", headers=headers(settings, "admin")), 200
    ))
    assert accepted["status"] == "accepted"
    progress = progress_of(client, settings, pid)
    # 999 of 1000 accepted weight, one committed `todo` left: not complete.
    assert progress["ratio"] == {"numerator": 999, "denominator": 1000}
    assert progress["complete"] is False


def test_accept_then_reopen_moves_the_numerator_by_exactly_the_weight(project):
    client, db, settings, pid = project
    task = make_task(client, settings, pid, weight=5, assignee=user_id(db, "viewer"))
    committed = commit(client, settings, pid, task)
    assert progress_of(client, settings, pid)["ratio"] == {"numerator": 0, "denominator": 5}
    accepted = accept(client, settings, pid, committed)
    after = progress_of(client, settings, pid)
    assert after["ratio"] == {"numerator": 5, "denominator": 5}
    assert after["complete"] is True
    reopened = task_action(
        client, settings, pid, accepted, "reopen", body={"reason": "Regression found"}
    )
    assert reopened["status"] == "in_progress"
    back = progress_of(client, settings, pid)
    assert back["ratio"] == {"numerator": 0, "denominator": 5}
    assert back["complete"] is False
    assert back["reopens"]["total"] == 1
    assert back["reopens"]["tasks"] == [
        # W5 §3.3 adds `task_title` from `delivery_scope_events.task_title`, the snapshot
        # column that keeps a `SET NULL` row readable — the panel showed bare task ids.
        {
            "task_id": task["id"],
            "count": 1,
            "last_at": back["reopens"]["tasks"][0]["last_at"],
            "task_title": task["title"],
        }
    ]


def test_committing_raises_only_the_denominator(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    first = make_task(client, settings, pid, weight=3, title="First", assignee=viewer)
    accept(client, settings, pid, commit(client, settings, pid, first))
    assert progress_of(client, settings, pid)["ratio"] == {"numerator": 3, "denominator": 3}
    second = make_task(client, settings, pid, weight=4, title="Second", assignee=viewer, key="t2")
    commit(client, settings, pid, second)
    progress = progress_of(client, settings, pid)
    assert progress["ratio"] == {"numerator": 3, "denominator": 7}
    assert progress["complete"] is False


def test_milestone_progress_follows_the_same_rule(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "M1"}, headers=headers(settings, "admin", key="ms1")
        ),
        201,
    )
    first = make_task(client, settings, pid, weight=2, title="A", assignee=viewer, milestone_id=milestone["id"])
    second = make_task(
        client, settings, pid, weight=2, title="B", assignee=viewer, milestone_id=milestone["id"], key="t2"
    )
    accept(client, settings, pid, commit(client, settings, pid, first))
    progress = progress_of(client, settings, pid)
    assert progress["milestones"] == [
        {
            "milestone_id": milestone["id"],
            "committed_weight": 2,
            "accepted_weight": 2,
            "committed_task_count": 1,
            "accepted_task_count": 1,
            "complete": True,
        }
    ]
    commit(client, settings, pid, second)
    after = progress_of(client, settings, pid)
    assert after["milestones"][0]["complete"] is False
    assert after["milestones"][0]["committed_weight"] == 4


def test_baseline_reports_both_current_and_original_and_the_scope_delta(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    first = make_task(client, settings, pid, weight=4, title="A", assignee=viewer)
    commit(client, settings, pid, first)
    project_row = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    created = data_of(
        client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={"reason": "Signed off"},
            headers=headers(settings, "admin", key="b1", if_match=project_row["version"]),
        ),
        201,
    )
    assert created["baseline"]["sequence"] == 1
    assert created["baseline"]["committed_weight"] == 4
    assert created["baseline"]["task_ids"] == [first["id"]]

    second = make_task(client, settings, pid, weight=6, title="B", assignee=viewer, key="t2")
    commit(client, settings, pid, second)
    rebased = data_of(
        client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={"reason": "Scope grew"},
            headers=headers(settings, "admin", key="b2", if_match=created["project"]["version"]),
        ),
        201,
    )
    assert rebased["baseline"]["sequence"] == 2

    progress = progress_of(client, settings, pid)
    assert progress["baseline"]["sequence"] == 2 and progress["baseline"]["committed_weight"] == 10
    # Re-baselining never becomes the new "original".
    assert progress["original_baseline"]["sequence"] == 1
    assert progress["original_baseline"]["committed_weight"] == 4
    assert progress["scope_delta"] == {"weight": 0, "task_count": 0}


def test_an_unchanged_committed_set_cannot_be_re_baselined(project):
    client, _, settings, pid = project
    row = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    first = data_of(
        client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={},
            headers=headers(settings, "admin", key="b1", if_match=row["version"]),
        ),
        201,
    )
    response = client.post(
        f"{PREFIX}/{pid}/scope/baseline",
        json={},
        headers=headers(settings, "admin", key="b2", if_match=first["project"]["version"]),
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "BASELINE_UNCHANGED"


def test_randomized_command_sequence_keeps_numerator_within_denominator(project):
    """Invariant 6: the numerator can never exceed the denominator, at any step, and
    `complete` always implies every committed unit is accepted."""
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    rng = random.Random(20261227)
    tasks = [
        make_task(client, settings, pid, weight=rng.randint(1, 9), title=f"T{index}", assignee=viewer, key=f"t{index}")
        for index in range(6)
    ]

    def current(task_id):
        return data_of(client.get(f"{PREFIX}/{pid}/tasks/{task_id}", headers=headers(settings, "admin")), 200)

    for _ in range(30):
        task = current(rng.choice(tasks)["id"])
        action = rng.choice(["commit", "uncommit", "accept", "reopen"])
        if action == "commit" and not task["committed"]:
            task_action(client, settings, pid, task, "commit")
        elif action == "uncommit" and task["committed"] and task["status"] != "accepted":
            task_action(client, settings, pid, task, "uncommit", body={"reason": "Descoped"})
        elif action == "accept" and task["status"] == "todo":
            accept(client, settings, pid, task)
        elif action == "reopen" and task["status"] == "accepted":
            task_action(client, settings, pid, task, "reopen", body={"reason": "Reopened"})
        progress = progress_of(client, settings, pid)
        assert progress["ratio"]["numerator"] <= progress["ratio"]["denominator"]
        assert progress["accepted_task_count"] <= progress["committed_task_count"]
        if progress["complete"]:
            assert progress["committed_task_count"] > 0
            assert progress["accepted_task_count"] == progress["committed_task_count"]
            assert progress["accepted_weight"] == progress["committed_weight"]


# --------------------------------------------------------------------------- #
# The activity feed (§5.2) and the task-list filters.
# --------------------------------------------------------------------------- #


def activity(client, settings, pid, *, actor="admin", **params):
    response = client.get(f"{PREFIX}/{pid}/activity", params=params, headers=headers(settings, actor))
    return data_of(response, 200)


def test_activity_is_newest_first_and_is_never_truncated_by_a_baseline(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    task = make_task(client, settings, pid, weight=3, assignee=viewer)
    committed = commit(client, settings, pid, task)
    row = data_of(client.get(f"{PREFIX}/{pid}", headers=headers(settings, "admin")), 200)
    data_of(
        client.post(
            f"{PREFIX}/{pid}/scope/baseline",
            json={"reason": "Agreed"},
            headers=headers(settings, "admin", key="b1", if_match=row["version"]),
        ),
        201,
    )
    accepted = accept(client, settings, pid, committed)
    task_action(client, settings, pid, accepted, "reopen", body={"reason": "Bug found"})

    feed = activity(client, settings, pid)
    assert feed["total"] == 3
    # Newest first, and the pre-baseline commit is still in the feed.
    assert [item["kind"] for item in feed["items"]] == ["reopened", "baseline_set", "task_committed"]
    assert feed["items"][0]["reason"] == "Bug found"
    assert feed["items"][0]["task_id"] == task["id"]
    assert feed["items"][0]["task_title"] == task["title"]
    assert feed["items"][0]["actor_user_id"] == user_id(db, "admin")
    assert feed["items"][-1]["committed_weight_after"] == 3
    # §6's counters *are* reset by the baseline; the feed is not.
    assert progress_of(client, settings, pid)["scope_changes"]["total"] == 0


def test_activity_can_be_filtered_by_kind_and_paginated(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    for index in range(3):
        task = make_task(
            client, settings, pid, weight=1, title=f"T{index}", assignee=viewer, key=f"t{index}"
        )
        commit(client, settings, pid, task)
    only = activity(client, settings, pid, kind="task_committed")
    assert only["total"] == 3 and {item["kind"] for item in only["items"]} == {"task_committed"}
    assert activity(client, settings, pid, kind="reopened")["total"] == 0
    page = activity(client, settings, pid, limit=2)
    assert len(page["items"]) == 2 and page["total"] == 3
    tail = activity(client, settings, pid, limit=2, offset=2)
    assert len(tail["items"]) == 1
    # An unknown kind is a query-validation 422, not a silent empty list.
    assert client.get(
        f"{PREFIX}/{pid}/activity", params={"kind": "invented"}, headers=headers(settings, "admin")
    ).status_code == 422


def test_activity_and_progress_are_scoped_by_object_authority(project):
    client, db, settings, pid = project
    for path in ("activity", "progress"):
        # A member can read both...
        assert client.get(f"{PREFIX}/{pid}/{path}", headers=headers(settings, "viewer")).status_code == 200
        # ...and a non-member cannot tell the project exists.
        assert client.get(f"{PREFIX}/{pid}/{path}", headers=headers(settings, "manager2")).status_code == 404


def test_the_task_list_filters_narrow_by_milestone_status_assignee_and_committed(project):
    client, db, settings, pid = project
    viewer = user_id(db, "viewer")
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "M1"}, headers=headers(settings, "admin", key="ms1")
        ),
        201,
    )
    assigned = make_task(
        client, settings, pid, title="Assigned", assignee=viewer, milestone_id=milestone["id"], key="t1"
    )
    loose = make_task(client, settings, pid, title="Loose", key="t2")
    commit(client, settings, pid, loose)

    def listed(**params):
        response = client.get(f"{PREFIX}/{pid}/tasks", params=params, headers=headers(settings, "admin"))
        return data_of(response, 200)

    assert listed()["total"] == 2
    assert [item["id"] for item in listed(milestone_id=milestone["id"])["items"]] == [assigned["id"]]
    assert [item["id"] for item in listed(assignee_user_id=viewer)["items"]] == [assigned["id"]]
    assert [item["id"] for item in listed(committed=True)["items"]] == [loose["id"]]
    assert [item["id"] for item in listed(committed=False)["items"]] == [assigned["id"]]
    assert listed(status="todo")["total"] == 2
    assert listed(status="accepted")["total"] == 0
    # Paging is bounded the same way everywhere.
    assert client.get(
        f"{PREFIX}/{pid}/tasks", params={"limit": 0}, headers=headers(settings, "admin")
    ).status_code == 422

"""W5 §6: `allowed_actions`, `allowed_status_targets` and `editable_fields`.

Covers plan test rows 9.2 (`allowed_actions` ≡ the write), 9.3 (replay purity and the
412-before-409 ordering), the `task.accept` half of 9.4, and 9.13 (the contract
snapshot), plus the §4 and §3.3 derived fields this wave added.

The point of every test here is the same: **a capability must predict what the write
actually does.** `authorized` is asserted against whether the write gets past
authorization, and for a full key `eligible`/`reason` against the write's business
outcome — not against a restatement of the predicate.

Runs on SQLite and PostgreSQL 17 through the existing `db_engine` fixture. Synthetic data
only.
"""

import pytest
from sqlalchemy import select

from backend.app.models import DELIVERY_TASK_STATUSES, DeliveryProjectMember, User
from backend.app.platform.delivery import authority as authz
from backend.app.platform.delivery import reviews as reviews_module
from backend.tests._w4_helpers import (
    PREFIX,
    add_member,
    advance_to_in_review,
    data_of,
    env,  # noqa: F401 — fixture
    envelope,
    headers,
    make_project,
    make_task,
    patch_task,
    progress_of,
    task_action,
    user_id,
)
from backend.tests.test_w5_read_models import (
    QueryCounter,
    commit_task,
    get_project,
    make_milestone,
    portfolio,
    tasks_of,
)
from backend.tests.test_w5_icon_routes import ICON_PNG, icon_path, project_version, upload

REVIEWS = "/api/v1/platform/reviews"

#: The authoritative key set per object (plan §6.1), icon keys included now that §7 has
#: landed: `icon.upload` is on the **project**, because it must be published when there is
#: no icon at all, and `icon.delete` is on the **icon**, which exists only when there is a
#: row to delete — the same split `repo_link.create` / `repo_link.delete` already uses.
PORTFOLIO_KEYS = {"project.create"}
PROJECT_KEYS = {
    "project.update",
    "member.add",
    "milestone.create",
    "task.create",
    "scope.baseline_set",
    "repo_link.create",
    "icon.upload",
}
MILESTONE_KEYS = {"milestone.update", "milestone.delete"}
MEMBER_KEYS = {"member.update", "member.delete"}
TASK_KEYS = {
    "task.update",
    "task.submit",
    "task.accept",
    "task.reopen",
    "task.commit",
    "task.uncommit",
}
REPO_LINK_KEYS = {"repo_link.delete"}
ICON_KEYS = {"icon.delete"}

#: Keys whose `eligible` is **always** `null`, because the outcome depends on the request
#: body a read does not have.
AUTHORIZATION_ONLY = (
    PORTFOLIO_KEYS
    | PROJECT_KEYS
    | {"milestone.update", "member.update", "task.update"}
)


def state(payload, key):
    return payload["allowed_actions"][key]


def assert_action_shape(entry):
    assert set(entry) == {"authorized", "eligible", "reason"}
    if not entry["authorized"]:
        # An unauthorized action never carries a reason: "you are not a manager here" and
        # "this is not actionable" must not be distinguishable.
        assert entry["eligible"] is None and entry["reason"] is None
    elif entry["eligible"] is True:
        assert entry["reason"] is None
    elif entry["eligible"] is False:
        assert entry["reason"] is not None


# --------------------------------------------------------------------------- #
# 9.2a — the key set equals the §6.1 table exactly, for every caller.
# --------------------------------------------------------------------------- #


@pytest.fixture
def populated(env):
    """One project carrying every object the capability table names."""
    client, db, settings = env
    project = make_project(client, settings, slug="caps")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    add_member(client, settings, project["id"], user_id(db, "manager"), kind="manager")
    milestone = make_milestone(client, settings, project["id"], title="Phase")
    task = make_task(
        client, settings, project["id"], assignee=viewer_id, milestone_id=milestone["id"]
    )
    data_of(
        client.post(
            f"{PREFIX}/{project['id']}/repo-link",
            json={"provider": "github", "provider_repo_id": "R_caps"},
            headers=headers(settings, "admin", key="link-caps"),
        ),
        201,
    )
    # An icon too, so the Icon object is part of the key-set assertion rather than a
    # `null` that proves nothing about `icon.delete`.
    upload(client, settings, project["id"], key="icon-caps")
    return client, db, settings, project, milestone, task


@pytest.mark.parametrize("actor", ("admin", "manager", "manager2", "viewer", "viewer2"))
def test_the_key_set_is_the_table_whatever_the_callers_authority(populated, actor):
    """A screen can rely on reading `allowed_actions["task.accept"].authorized` without an
    existence check: no key is missing, and **no key is present that the table does not
    list** — driven for every role and every authority, including the ones that see
    nothing at all."""
    client, _db, settings, project, _milestone, _task = populated
    listing = portfolio(client, settings, actor=actor, query="?limit=100")
    assert set(listing["allowed_actions"]) == PORTFOLIO_KEYS
    assert_action_shape(state(listing, "project.create"))
    # And it is in `data`, with `meta` carrying no capability key at all.
    body = client.get(f"{PREFIX}?limit=100", headers=headers(settings, actor)).json()
    assert body["meta"] == {}

    for item in listing["items"]:
        assert set(item["allowed_actions"]) == PROJECT_KEYS

    if actor in ("manager2", "viewer2"):
        # No authority at all: the project-scoped reads are the generic 404 and there is
        # nothing further to assert here.
        assert listing["items"] == []
        return

    detail = get_project(client, settings, project["id"], actor=actor)
    assert set(detail["allowed_actions"]) == PROJECT_KEYS
    assert set(detail["repo_link"]["allowed_actions"]) == REPO_LINK_KEYS
    assert set(detail["icon"]["allowed_actions"]) == ICON_KEYS
    assert_action_shape(detail["icon"]["allowed_actions"]["icon.delete"])
    for entry in detail["allowed_actions"].values():
        assert_action_shape(entry)

    milestones = data_of(
        client.get(f"{PREFIX}/{project['id']}/milestones", headers=headers(settings, actor)), 200
    )
    for item in milestones["items"]:
        assert set(item["allowed_actions"]) == MILESTONE_KEYS

    members = data_of(
        client.get(f"{PREFIX}/{project['id']}/members", headers=headers(settings, actor)), 200
    )
    for item in members["items"]:
        assert set(item["allowed_actions"]) == MEMBER_KEYS

    for item in tasks_of(client, settings, project["id"], actor=actor)["items"]:
        assert set(item["allowed_actions"]) == TASK_KEYS
        assert "allowed_status_targets" in item and "editable_fields" in item
        for entry in item["allowed_actions"].values():
            assert_action_shape(entry)


@pytest.mark.parametrize("actor", ("admin", "manager", "viewer"))
def test_authorization_only_keys_are_present_with_a_null_eligible(populated, actor):
    """The test that stops "unknown eligibility" from degrading into "absent capability":
    under every authority — **including the ones that would succeed** — the entry exists,
    `eligible is None` and `reason is None`."""
    client, _db, settings, project, _milestone, task = populated
    payloads = [
        portfolio(client, settings, actor=actor),
        get_project(client, settings, project["id"], actor=actor),
        data_of(
            client.get(f"{PREFIX}/{project['id']}/milestones", headers=headers(settings, actor)),
            200,
        )["items"][0],
        data_of(
            client.get(f"{PREFIX}/{project['id']}/members", headers=headers(settings, actor)), 200
        )["items"][0],
        data_of(
            client.get(
                f"{PREFIX}/{project['id']}/tasks/{task['id']}", headers=headers(settings, actor)
            ),
            200,
        ),
    ]
    seen = set()
    for payload in payloads:
        for key, entry in payload["allowed_actions"].items():
            if key in AUTHORIZATION_ONLY:
                seen.add(key)
                assert entry["eligible"] is None, key
                assert entry["reason"] is None, key
    assert seen == AUTHORIZATION_ONLY


def test_an_empty_portfolio_still_publishes_the_collection_capability(env):
    client, _db, settings = env
    make_project(client, settings, slug="hidden-from-both")
    manager_empty = portfolio(client, settings, actor="manager2")
    assert manager_empty["items"] == []
    assert state(manager_empty, "project.create") == {
        "authorized": True,
        "eligible": None,
        "reason": None,
    }
    viewer_empty = portfolio(client, settings, actor="viewer2")
    assert state(viewer_empty, "project.create")["authorized"] is False


# --------------------------------------------------------------------------- #
# 9.2b — `authorized` is true iff the write gets past authorization.
# --------------------------------------------------------------------------- #


def _attempt(client, settings, actor, method, path, *, body=None, if_match=None, key=None):
    sent = headers(settings, actor, key=key, if_match=if_match)
    return client.request(method, path, json=body if body is not None else {}, headers=sent)


@pytest.mark.parametrize("actor", ("admin", "manager", "viewer"))
def test_project_capabilities_predict_the_writes_authorization(populated, actor):
    """`authorized` is `true` **iff** driving the write gets past authorization: a 2xx, or
    a 409/422 that is not an authorization refusal. A denied one is the generic 404."""
    client, db, settings, project, milestone, task = populated
    detail = get_project(client, settings, project["id"], actor=actor)

    attempts = {
        "project.update": ("PATCH", f"{PREFIX}/{project['id']}", {"name": "Renamed"}, True),
        "member.add": (
            "POST",
            f"{PREFIX}/{project['id']}/members",
            {"user_id": user_id(db, "viewer2"), "kind": "member"},
            False,
        ),
        "milestone.create": (
            "POST",
            f"{PREFIX}/{project['id']}/milestones",
            {"title": f"New {actor}"},
            False,
        ),
        "task.create": (
            "POST",
            f"{PREFIX}/{project['id']}/tasks",
            {"title": f"New {actor}", "weight": 3},
            False,
        ),
        "scope.baseline_set": (
            "POST",
            f"{PREFIX}/{project['id']}/scope/baseline",
            {"reason": "agreed"},
            True,
        ),
        "repo_link.create": (
            "POST",
            f"{PREFIX}/{project['id']}/repo-link",
            {"provider": "github", "provider_repo_id": f"R_{actor}"},
            False,
        ),
    }
    for key, (method, path, body, needs_version) in attempts.items():
        # Re-read the version before each attempt: an earlier success in this loop bumps
        # the project, and a stale `If-Match` would answer 412 instead of telling us
        # anything about authorization.
        if_match = (
            get_project(client, settings, project["id"], actor=actor)["version"]
            if needs_version
            else None
        )
        response = _attempt(
            client,
            settings,
            actor,
            method,
            path,
            body=body,
            if_match=if_match,
            key=f"{key}-{actor}",
        )
        authorized = state(detail, key)["authorized"]
        if authorized:
            assert response.status_code != 404, (key, response.text)
            assert response.status_code in (200, 201, 409, 422), (key, response.text)
        else:
            # A denied write is the generic 404 — never a 403, and never a coded refusal
            # that would confirm the object's state.
            assert response.status_code == 404, (key, response.text)
            assert response.json()["error"]["code"] == "HTTP_ERROR"

    # `icon.upload` is the one capability whose write carries raw bytes rather than a
    # JSON body, so it is driven beside the loop. Its 404 for an unauthorized caller is
    # also the §7.4 guarantee that authorization ran before the body was read.
    response = client.put(
        icon_path(project["id"]),
        content=ICON_PNG,
        headers={
            **headers(
                settings,
                actor,
                key=f"icon-upload-{actor}",
                if_match=project_version(client, settings, project["id"], actor=actor),
            ),
            "Content-Type": "image/png",
        },
    )
    if state(detail, "icon.upload")["authorized"]:
        assert response.status_code == 200, response.text
    else:
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "HTTP_ERROR"


@pytest.mark.parametrize("actor", ("admin", "manager", "viewer"))
def test_task_capabilities_predict_the_writes_authorization(populated, actor):
    client, _db, settings, project, _milestone, task = populated
    read = data_of(
        client.get(f"{PREFIX}/{project['id']}/tasks/{task['id']}", headers=headers(settings, actor)),
        200,
    )
    for key, action in (
        ("task.submit", "submit"),
        ("task.accept", "accept"),
        ("task.reopen", "reopen"),
        ("task.commit", "commit"),
        ("task.uncommit", "uncommit"),
    ):
        body = {"reason": "because"} if action in ("reopen", "uncommit") else {}
        response = _attempt(
            client,
            settings,
            actor,
            "POST",
            f"{PREFIX}/{project['id']}/tasks/{task['id']}/{action}",
            body=body,
            if_match=read["version"],
        )
        if state(read, key)["authorized"]:
            assert response.status_code != 404, (key, response.text)
        else:
            assert response.status_code == 404, (key, response.text)


# --------------------------------------------------------------------------- #
# 9.2c — for a **full** key, `eligible`/`reason` predicts the write's exact code.
# --------------------------------------------------------------------------- #


def _task_read(client, settings, project_id, task_id, actor="admin"):
    return data_of(
        client.get(f"{PREFIX}/{project_id}/tasks/{task_id}", headers=headers(settings, actor)), 200
    )


@pytest.mark.parametrize("action", ("submit", "accept", "reopen", "commit", "uncommit"))
def test_a_full_keys_verdict_matches_the_write_at_every_status(env, action):
    """Walk one task through `todo → in_progress → in_review → accepted` and, at each
    stop, drive the write the capability describes: an `eligible: true` must reach a 2xx
    and an `eligible: false` must produce exactly the published `reason`."""
    client, db, settings = env
    project = make_project(client, settings, slug=f"verdict-{action}")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    key = f"task.{action}"

    seen_eligible = False
    seen_ineligible = False
    for stage in ("todo", "in_progress", "in_review", "accepted"):
        task = make_task(
            client, settings, project["id"], title=f"{action}-{stage}", assignee=viewer_id
        )
        if stage != "todo":
            task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
        if stage in ("in_review", "accepted"):
            task = task_action(client, settings, project["id"], task, "submit", actor="viewer")
        if stage == "accepted":
            task = task_action(client, settings, project["id"], task, "accept", actor="admin")

        read = _task_read(client, settings, project["id"], task["id"])
        entry = state(read, key)
        assert entry["authorized"] is True
        response = _attempt(
            client,
            settings,
            "admin",
            "POST",
            f"{PREFIX}/{project['id']}/tasks/{task['id']}/{action}",
            body={"reason": "because"} if action in ("reopen", "uncommit") else {},
            if_match=read["version"],
        )
        if entry["eligible"]:
            seen_eligible = True
            assert response.status_code == 200, (stage, response.text)
        else:
            seen_ineligible = True
            assert response.status_code in (409, 422), (stage, response.text)
            assert response.json()["error"]["code"] == entry["reason"], (stage, response.text)
    # `commit` and `uncommit` turn on `committed`, not on status, so a status walk can
    # only ever show one of their halves; their other half is asserted by
    # `test_uncommit_reports_cannot_uncommit_accepted_not_scope_unchanged` and by
    # `test_editable_fields_drops_weight_once_committed_and_restores_it_on_uncommit`.
    if action in ("submit", "accept", "reopen"):
        assert seen_eligible and seen_ineligible
    else:
        assert seen_eligible or seen_ineligible


def test_uncommit_reports_cannot_uncommit_accepted_not_scope_unchanged(env):
    client, db, settings = env
    project = make_project(client, settings, slug="uncommit-accepted")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], weight=4, assignee=viewer_id)
    task = commit_task(client, settings, project["id"], task)
    task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
    task = task_action(client, settings, project["id"], task, "submit", actor="viewer")
    task = task_action(client, settings, project["id"], task, "accept", actor="admin")

    read = _task_read(client, settings, project["id"], task["id"])
    assert state(read, "task.uncommit") == {
        "authorized": True,
        "eligible": False,
        "reason": "CANNOT_UNCOMMIT_ACCEPTED",
    }
    response = _attempt(
        client,
        settings,
        "admin",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{task['id']}/uncommit",
        body={"reason": "because"},
        if_match=read["version"],
    )
    envelope(response, 409, code="CANNOT_UNCOMMIT_ACCEPTED")


def test_milestone_delete_predicts_milestone_not_empty(env):
    client, _db, settings = env
    project = make_project(client, settings, slug="ms-delete")
    empty = make_milestone(client, settings, project["id"], title="Empty", sort_order=0)
    full_one = make_milestone(client, settings, project["id"], title="Full", sort_order=1)
    make_task(client, settings, project["id"], title="T", milestone_id=full_one["id"])

    listed = {
        row["id"]: row
        for row in data_of(
            client.get(f"{PREFIX}/{project['id']}/milestones", headers=headers(settings, "admin")),
            200,
        )["items"]
    }
    assert state(listed[empty["id"]], "milestone.delete") == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }
    assert state(listed[full_one["id"]], "milestone.delete") == {
        "authorized": True,
        "eligible": False,
        "reason": "MILESTONE_NOT_EMPTY",
    }
    refused = client.delete(
        f"{PREFIX}/{project['id']}/milestones/{full_one['id']}",
        headers=headers(settings, "admin", if_match=listed[full_one["id"]]["version"]),
    )
    envelope(refused, 409, code="MILESTONE_NOT_EMPTY")
    allowed = client.delete(
        f"{PREFIX}/{project['id']}/milestones/{empty['id']}",
        headers=headers(settings, "admin", if_match=listed[empty["id"]]["version"]),
    )
    assert data_of(allowed, 200) == {"deleted": True}


def test_member_delete_predicts_last_manager_and_member_has_tasks(env):
    client, db, settings = env
    project = make_project(client, settings, slug="member-delete")
    viewer_id = user_id(db, "viewer")
    other_id = user_id(db, "viewer2")
    add_member(client, settings, project["id"], viewer_id)
    add_member(client, settings, project["id"], other_id)
    make_task(client, settings, project["id"], title="Held", assignee=viewer_id)

    rows = {
        row["user_id"]: row
        for row in data_of(
            client.get(f"{PREFIX}/{project['id']}/members", headers=headers(settings, "admin")), 200
        )["items"]
    }
    # The creator is the project's only manager row, so removing them is `LAST_MANAGER`.
    admin_row = rows[user_id(db, "admin")]
    assert state(admin_row, "member.delete")["reason"] == "LAST_MANAGER"
    assert state(rows[viewer_id], "member.delete")["reason"] == "MEMBER_HAS_TASKS"
    assert state(rows[other_id], "member.delete") == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }

    for row, expected in (
        (admin_row, "LAST_MANAGER"),
        (rows[viewer_id], "MEMBER_HAS_TASKS"),
    ):
        response = client.delete(
            f"{PREFIX}/{project['id']}/members/{row['id']}",
            headers=headers(settings, "admin", if_match=row["version"]),
        )
        envelope(response, 409, code=expected)
    removable = rows[other_id]
    assert data_of(
        client.delete(
            f"{PREFIX}/{project['id']}/members/{removable['id']}",
            headers=headers(settings, "admin", if_match=removable["version"]),
        ),
        200,
    ) == {"deleted": True}


def test_the_reads_manager_count_equals_count_project_managers(env):
    """A fixture with one manager account plus a `viewer` holding a stale `kind='manager'`
    row: W4's floor counts manager **rows** with no join to `users`, so it counts 2, and
    the read must not be stricter than the write — `member.delete` stays eligible."""
    from backend.app.platform.delivery.concurrency import count_project_managers

    client, db, settings = env
    project = make_project(client, settings, slug="stale-floor")
    viewer_id = user_id(db, "viewer")
    db.add(DeliveryProjectMember(project_id=project["id"], user_id=viewer_id, kind="manager"))
    db.commit()
    assert count_project_managers(db, project["id"]) == 2

    rows = {
        row["user_id"]: row
        for row in data_of(
            client.get(f"{PREFIX}/{project['id']}/members", headers=headers(settings, "admin")), 200
        )["items"]
    }
    admin_row = rows[user_id(db, "admin")]
    assert state(admin_row, "member.delete") == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }
    # And the write agrees: the stale row satisfies the floor.
    assert data_of(
        client.delete(
            f"{PREFIX}/{project['id']}/members/{admin_row['id']}",
            headers=headers(settings, "admin", if_match=admin_row["version"]),
        ),
        200,
    ) == {"deleted": True}


# --------------------------------------------------------------------------- #
# 9.2d — `allowed_status_targets` and `editable_fields` are exactly the accepted sets.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("actor", ("admin", "viewer"))
def test_allowed_status_targets_is_exactly_the_accepted_set(env, actor):
    """For each (authority, current status) pair, every status in the list is accepted by
    `PATCH` and every status outside it is refused. An `in_review` and an `accepted` task
    both assert `[]`."""
    client, db, settings = env
    project = make_project(client, settings, slug=f"targets-{actor}")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)

    for stage, expected in (
        ("todo", ["in_progress"]),
        ("in_progress", ["todo"]),
        ("in_review", []),
        ("accepted", []),
    ):
        task = make_task(
            client, settings, project["id"], title=f"{actor}-{stage}", assignee=viewer_id
        )
        if stage != "todo":
            task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
        if stage in ("in_review", "accepted"):
            task = task_action(client, settings, project["id"], task, "submit", actor="viewer")
        if stage == "accepted":
            task = task_action(client, settings, project["id"], task, "accept", actor="admin")

        read = _task_read(client, settings, project["id"], task["id"], actor=actor)
        assert read["allowed_status_targets"] == expected, (actor, stage)

        for status in ("todo", "in_progress"):
            # Re-read: a successful probe plus its restore both bump the task.
            current = _task_read(client, settings, project["id"], task["id"], actor=actor)
            response = client.patch(
                f"{PREFIX}/{project['id']}/tasks/{task['id']}",
                json={"status": status},
                headers=headers(settings, actor, if_match=current["version"]),
            )
            if status in expected:
                assert response.status_code == 200, (actor, stage, status, response.text)
                # Put it back so the next probe starts from the same state.
                moved = response.json()["data"]
                client.patch(
                    f"{PREFIX}/{project['id']}/tasks/{task['id']}",
                    json={"status": stage},
                    headers=headers(settings, actor, if_match=moved["version"]),
                )
            else:
                # `status` is not a manager-only field, so authorization passes for both
                # actors here and the edge check is what refuses.
                envelope(response, 409, code="INVALID_TRANSITION")


def test_editable_fields_drops_weight_once_committed_and_restores_it_on_uncommit(env):
    client, _db, settings = env
    project = make_project(client, settings, slug="editable-weight")
    task = make_task(client, settings, project["id"], weight=5, title="W")

    read = _task_read(client, settings, project["id"], task["id"])
    assert read["editable_fields"] == [
        "title",
        "weight",
        "milestone_id",
        "assignee_user_id",
        "description",
        "status",
    ]

    committed = commit_task(client, settings, project["id"], task)
    read = _task_read(client, settings, project["id"], committed["id"])
    assert "weight" not in read["editable_fields"]
    refused = client.patch(
        f"{PREFIX}/{project['id']}/tasks/{task['id']}",
        json={"weight": 9},
        headers=headers(settings, "admin", if_match=read["version"]),
    )
    envelope(refused, 409, code="WEIGHT_IMMUTABLE")

    uncommitted = task_action(
        client, settings, project["id"], read, "uncommit", body={"reason": "descoped"}
    )
    read = _task_read(client, settings, project["id"], uncommitted["id"])
    assert "weight" in read["editable_fields"]
    assert (
        patch_task(client, settings, project["id"], read, {"weight": 9})["weight"] == 9
    )


def test_editable_fields_drops_status_when_no_target_is_reachable(env):
    client, db, settings = env
    project = make_project(client, settings, slug="editable-status")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], assignee=viewer_id)
    task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
    task = task_action(client, settings, project["id"], task, "submit", actor="viewer")

    read = _task_read(client, settings, project["id"], task["id"])
    assert read["allowed_status_targets"] == []
    assert "status" not in read["editable_fields"]
    refused = client.patch(
        f"{PREFIX}/{project['id']}/tasks/{task['id']}",
        json={"status": "todo"},
        headers=headers(settings, "admin", if_match=read["version"]),
    )
    envelope(refused, 409, code="INVALID_TRANSITION")

    reopened = task_action(
        client, settings, project["id"], read, "reopen", body={"reason": "more work"}
    )
    read = _task_read(client, settings, project["id"], reopened["id"])
    assert read["allowed_status_targets"] == ["todo"]
    assert "status" in read["editable_fields"]
    assert patch_task(client, settings, project["id"], read, {"status": "todo"})["status"] == "todo"


def test_an_assignee_gets_the_two_field_list_and_a_manager_only_field_is_422(env):
    client, db, settings = env
    project = make_project(client, settings, slug="editable-assignee")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], assignee=viewer_id)

    read = _task_read(client, settings, project["id"], task["id"], actor="viewer")
    assert read["editable_fields"] == ["description", "status"]
    assert state(read, "task.update")["authorized"] is True
    # Every field in the list is accepted.
    assert (
        patch_task(client, settings, project["id"], read, {"description": "mine"}, actor="viewer")[
            "description"
        ]
        == "mine"
    )
    read = _task_read(client, settings, project["id"], task["id"], actor="viewer")
    for field, value in (
        ("title", "Renamed"),
        ("weight", 7),
        ("milestone_id", None),
        ("assignee_user_id", viewer_id),
    ):
        response = client.patch(
            f"{PREFIX}/{project['id']}/tasks/{task['id']}",
            json={field: value},
            headers=headers(settings, "viewer", if_match=read["version"]),
        )
        # `authorize_task_patch` refuses on the manager-only field set *before* the
        # handler body runs.
        envelope(response, 422, code="FIELD_NOT_PERMITTED")


def test_a_non_assignee_member_gets_empty_lists_and_the_generic_404(env):
    """**r5 minor 1.** A project member who is not the task's assignee gets empty
    editability lists, and a *valid* `status` or `title` PATCH is the generic **404**,
    decided before any field or transition check. The 422/409 expectations above are
    scoped to authorized editors precisely because of this case."""
    client, db, settings = env
    project = make_project(client, settings, slug="non-assignee")
    assignee_id = user_id(db, "viewer")
    bystander_id = user_id(db, "viewer2")
    add_member(client, settings, project["id"], assignee_id)
    add_member(client, settings, project["id"], bystander_id)
    task = make_task(client, settings, project["id"], assignee=assignee_id)

    read = _task_read(client, settings, project["id"], task["id"], actor="viewer2")
    assert read["editable_fields"] == []
    assert read["allowed_status_targets"] == []
    assert state(read, "task.update") == {"authorized": False, "eligible": None, "reason": None}
    assert state(read, "task.submit") == {"authorized": False, "eligible": None, "reason": None}

    for body in ({"status": "in_progress"}, {"title": "Renamed"}, {"description": "theirs"}):
        response = client.patch(
            f"{PREFIX}/{project['id']}/tasks/{task['id']}",
            json=body,
            headers=headers(settings, "viewer2", if_match=read["version"]),
        )
        assert response.status_code == 404, (body, response.text)
        assert response.json()["error"]["code"] == "HTTP_ERROR"
        assert response.json()["error"]["message"] == "Not found"
    # Submit is the same refusal, for the same reason.
    submit = _attempt(
        client,
        settings,
        "viewer2",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{task['id']}/submit",
        if_match=read["version"],
    )
    assert submit.status_code == 404


# --------------------------------------------------------------------------- #
# 9.3 — replay purity, and 412 before 409.
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Precedence: every **full** capability whose write has more than one refusal, driven
# at the state where two of them apply at once. Only two capabilities can ever be in
# that position — the rest have a single refusal each, and `task.uncommit`'s two are
# mutually exclusive by construction (see below).
# --------------------------------------------------------------------------- #


def test_accept_reports_self_acceptance_before_status_on_an_already_accepted_task(env):
    """**Round-2 Important.** `accept` classifies self-submission *before* status, and
    accepting does **not** clear `submitted_by_user_id` — so the original submitter
    reading a task another reviewer already accepted has **both** refusals in play, and
    the write answers `SELF_ACCEPTANCE_FORBIDDEN`. Reporting `TASK_NOT_IN_REVIEW` there
    broke the exact-reason contract."""
    client, db, settings = env
    project = make_project(client, settings, slug="accept-precedence")
    manager_id = user_id(db, "manager")
    add_member(client, settings, project["id"], manager_id, kind="manager")
    task = make_task(client, settings, project["id"], assignee=manager_id)
    task = patch_task(
        client, settings, project["id"], task, {"status": "in_progress"}, actor="manager"
    )
    # `manager` submits; a *different* reviewer accepts.
    task = task_action(client, settings, project["id"], task, "submit", actor="manager")
    accepted = task_action(client, settings, project["id"], task, "accept", actor="admin")
    assert accepted["status"] == "accepted"
    assert accepted["submitted_by_user_id"] == manager_id, "accept must keep the submitter"

    read = _task_read(client, settings, project["id"], accepted["id"], actor="manager")
    assert state(read, "task.accept") == {
        "authorized": True,
        "eligible": False,
        "reason": "SELF_ACCEPTANCE_FORBIDDEN",
    }
    # And the write agrees, with the *current* version so nothing is masked by a 412.
    refused = _attempt(
        client,
        settings,
        "manager",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{accepted['id']}/accept",
        if_match=read["version"],
    )
    envelope(refused, 409, code="SELF_ACCEPTANCE_FORBIDDEN")

    # A reviewer who did *not* submit it sees only the status refusal on the same row.
    other = _task_read(client, settings, project["id"], accepted["id"], actor="admin2")
    assert state(other, "task.accept")["reason"] == "TASK_NOT_IN_REVIEW"
    also_refused = _attempt(
        client,
        settings,
        "admin2",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{accepted['id']}/accept",
        if_match=other["version"],
    )
    envelope(also_refused, 409, code="TASK_NOT_IN_REVIEW")


@pytest.mark.parametrize("stage", ("todo", "in_progress", "accepted"))
def test_accept_reports_self_acceptance_at_every_status_the_submitter_survives(env, stage):
    """The precedence holds wherever a submitter is still recorded, not just at
    `accepted`. `reopen` clears the submitter, so `in_progress`-after-reopen is the
    control: there the submitter is gone and the status refusal is correct."""
    client, db, settings = env
    project = make_project(client, settings, slug=f"accept-prec-{stage.replace(chr(95), chr(45))}")
    manager_id = user_id(db, "manager")
    add_member(client, settings, project["id"], manager_id, kind="manager")
    task = make_task(client, settings, project["id"], assignee=manager_id)

    if stage == "todo":
        # Never submitted: no submitter, so the status refusal is the right one.
        read = _task_read(client, settings, project["id"], task["id"], actor="manager")
        assert read["submitted_by_user_id"] is None
        expected = "TASK_NOT_IN_REVIEW"
    else:
        task = patch_task(
            client, settings, project["id"], task, {"status": "in_progress"}, actor="manager"
        )
        task = task_action(client, settings, project["id"], task, "submit", actor="manager")
        if stage == "in_progress":
            task = task_action(
                client, settings, project["id"], task, "reopen", actor="admin",
                body={"reason": "more work"},
            )
            read = _task_read(client, settings, project["id"], task["id"], actor="manager")
            assert read["submitted_by_user_id"] is None, "reopen clears the submitter"
            expected = "TASK_NOT_IN_REVIEW"
        else:
            task = task_action(client, settings, project["id"], task, "accept", actor="admin")
            read = _task_read(client, settings, project["id"], task["id"], actor="manager")
            expected = "SELF_ACCEPTANCE_FORBIDDEN"

    assert state(read, "task.accept")["reason"] == expected
    response = _attempt(
        client,
        settings,
        "manager",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{task['id']}/accept",
        if_match=read["version"],
    )
    envelope(response, 409, code=expected)


def test_member_delete_reports_last_manager_before_member_has_tasks(env):
    """The other capability with two refusals that can apply together: a project's **sole
    manager** who also **holds assigned tasks**. The handler checks the manager floor
    first, so the read must publish `LAST_MANAGER`."""
    client, db, settings = env
    project = make_project(client, settings, slug="member-precedence")
    admin_id = user_id(db, "admin")
    # The creator is the only manager row; give them a task as well, so both refusals
    # are live on the same membership.
    make_task(client, settings, project["id"], title="Held by the only manager", assignee=admin_id)

    row = next(
        item
        for item in data_of(
            client.get(f"{PREFIX}/{project['id']}/members", headers=headers(settings, "admin")), 200
        )["items"]
        if item["user_id"] == admin_id
    )
    assert row["kind"] == "manager"
    assert state(row, "member.delete") == {
        "authorized": True,
        "eligible": False,
        "reason": "LAST_MANAGER",
    }
    response = client.delete(
        f"{PREFIX}/{project['id']}/members/{row['id']}",
        headers=headers(settings, "admin", if_match=row["version"]),
    )
    envelope(response, 409, code="LAST_MANAGER")

    # Add a second manager: the floor is satisfied, so the *other* refusal surfaces — on
    # both the read and the write, which is what proves the first one was precedence and
    # not the only check.
    add_member(client, settings, project["id"], user_id(db, "manager"), kind="manager")
    row = next(
        item
        for item in data_of(
            client.get(f"{PREFIX}/{project['id']}/members", headers=headers(settings, "admin")), 200
        )["items"]
        if item["user_id"] == admin_id
    )
    assert state(row, "member.delete")["reason"] == "MEMBER_HAS_TASKS"
    envelope(
        client.delete(
            f"{PREFIX}/{project['id']}/members/{row['id']}",
            headers=headers(settings, "admin", if_match=row["version"]),
        ),
        409,
        code="MEMBER_HAS_TASKS",
    )


def test_uncommits_two_refusals_are_mutually_exclusive(env):
    """`task.uncommit` looks like a third precedence case and is not:
    `CANNOT_UNCOMMIT_ACCEPTED` needs `committed = true` and `SCOPE_UNCHANGED` needs
    `committed = false`, so they can never both apply. The case that *looks* like an
    overlap — an **accepted but uncommitted** task — falls through to `SCOPE_UNCHANGED`
    in the handler, and the read must say the same."""
    client, db, settings = env
    project = make_project(client, settings, slug="uncommit-exclusive")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], weight=3, assignee=viewer_id)
    task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
    task = task_action(client, settings, project["id"], task, "submit", actor="viewer")
    task = task_action(client, settings, project["id"], task, "accept", actor="admin")

    read = _task_read(client, settings, project["id"], task["id"])
    assert read["status"] == "accepted" and read["committed"] is False
    assert state(read, "task.uncommit")["reason"] == "SCOPE_UNCHANGED"
    response = _attempt(
        client,
        settings,
        "admin",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{task['id']}/uncommit",
        body={"reason": "because"},
        if_match=read["version"],
    )
    envelope(response, 409, code="SCOPE_UNCHANGED")


def test_every_multi_refusal_full_capability_has_a_precedence_test():
    """A guard on the guard: if a future `eligible_*` grows a second refusal, this fails
    until someone adds the overlap test for it. The map is read off the predicates'
    source, so it cannot drift from them silently."""
    import inspect

    covered = {
        # capability -> the test above that drives the overlap (or proves there is none)
        "eligible_task_accept": "test_accept_reports_self_acceptance_before_status_on_an_already_accepted_task",
        "eligible_member_delete": "test_member_delete_reports_last_manager_before_member_has_tasks",
        "eligible_task_uncommit": "test_uncommits_two_refusals_are_mutually_exclusive",
    }
    multi = {}
    for name in dir(authz):
        if not name.startswith("eligible_"):
            continue
        source = inspect.getsource(getattr(authz, name))
        codes = {
            line.split('"')[1]
            for line in source.splitlines()
            if 'return "' in line or '"' in line and "return" in line
        }
        codes = {code for code in codes if code.isupper() and "_" in code}
        if len(codes) > 1:
            multi[name] = codes
    assert set(multi) == set(covered), (
        f"capabilities with more than one refusal: {sorted(multi)}; "
        f"covered: {sorted(covered)}"
    )


def _spy_on_every_eligible_predicate(monkeypatch) -> list[str]:
    """Instrument **every** `eligible_*` in the module, so a newly added one is covered
    without anybody remembering to list it."""
    calls: list[str] = []
    names = [n for n in dir(authz) if n.startswith("eligible_")]
    assert names, "the spy found no eligibility predicates to watch"
    for name in names:
        original = getattr(authz, name)

        def spy(*args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(authz, name, spy)
    return calls


@pytest.mark.parametrize("target", ("member", "milestone", "icon"))
def test_no_eligibility_predicate_is_reached_on_a_replayed_delete(env, monkeypatch, target):
    """**Round-2 minor.** Plan §9.3 requires `delete` in the replay-purity set, and it is
    the most load-bearing of the four: a `DELETE`'s replay must still succeed **when the
    object is already gone** — the original request removed it, and absence is not an
    authorization failure. If the replay gate reached `eligible_member_delete` it would be
    re-deciding `LAST_MANAGER` / `MEMBER_HAS_TASKS` against a row that no longer exists."""
    client, db, settings = env
    project = make_project(client, settings, slug=f"replay-delete-{target}")
    if target == "member":
        add_member(client, settings, project["id"], user_id(db, "manager"), kind="manager")
        row = next(
            item
            for item in data_of(
                client.get(
                    f"{PREFIX}/{project['id']}/members", headers=headers(settings, "admin")
                ),
                200,
            )["items"]
            if item["user_id"] == user_id(db, "manager")
        )
        path = f"{PREFIX}/{project['id']}/members/{row['id']}"
    elif target == "milestone":
        row = make_milestone(client, settings, project["id"], title="Doomed")
        path = f"{PREFIX}/{project['id']}/milestones/{row['id']}"
    else:
        # The icon's `If-Match` is the **project's** version, which the upload itself
        # bumped — so the "fresh key" probe below has to carry the version left after the
        # first delete, not the one the delete consumed.
        upload(client, settings, project["id"], key="doomed-icon")
        row = {"version": project_version(client, settings, project["id"])}
        path = icon_path(project["id"])

    calls = _spy_on_every_eligible_predicate(monkeypatch)
    key = f"replay-delete-{target}"
    first = client.delete(path, headers=headers(settings, "admin", key=key, if_match=row["version"]))
    assert data_of(first, 200) == {"deleted": True}
    calls.clear()

    # The same key and the same now-stale `If-Match`, against a row that is **gone**.
    replay = client.delete(path, headers=headers(settings, "admin", key=key, if_match=row["version"]))
    assert data_of(replay, 200) == {"deleted": True}
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert calls == [], f"a replayed delete reached {calls}"

    # A *different* key against the gone row is the generic 404: the replay succeeded
    # because of the receipt, not because deletes became idempotent. The icon's validator
    # is the project's, which the delete just bumped, so it is re-read — a stale one would
    # answer 412 and the test would never reach the question it is asking.
    fresh_version = (
        project_version(client, settings, project["id"]) if target == "icon" else row["version"]
    )
    fresh = client.delete(
        path, headers=headers(settings, "admin", key=f"{key}-fresh", if_match=fresh_version)
    )
    assert fresh.status_code == 404, fresh.text


@pytest.mark.parametrize("action", ("submit", "accept", "reopen"))
def test_no_eligibility_predicate_is_reached_on_a_replay(env, monkeypatch, action):
    """The guard that stops a later refactor from folding state back into authorization:
    a replayed write must reach **no** `eligible_*` predicate, because a replay
    legitimately describes state that has already been committed."""
    client, db, settings = env
    project = make_project(client, settings, slug=f"replay-{action}")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], assignee=viewer_id)
    task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
    if action != "submit":
        task = task_action(client, settings, project["id"], task, "submit", actor="viewer")
    if action == "reopen":
        task = task_action(client, settings, project["id"], task, "accept", actor="admin")

    calls = _spy_on_every_eligible_predicate(monkeypatch)

    body = {"reason": "because"} if action == "reopen" else {}
    key = f"replay-{action}"
    first = _attempt(
        client,
        settings,
        "admin" if action != "submit" else "viewer",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{task['id']}/{action}",
        body=body,
        if_match=task["version"],
        key=key,
    )
    assert first.status_code == 200, first.text
    calls.clear()
    # The same key, and the now-stale original `If-Match`: the receipt is resolved first,
    # so this replays the stored 200 rather than failing the version check.
    replay = _attempt(
        client,
        settings,
        "admin" if action != "submit" else "viewer",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{task['id']}/{action}",
        body=body,
        if_match=task["version"],
        key=key,
    )
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert calls == [], f"a replay reached {calls}"


def test_a_stale_and_ineligible_request_is_412_not_409(env):
    """The W4 ordering, re-asserted after §6: a stale `If-Match` is reported **before** any
    business refusal, because a 409 about state the caller already moved past is useless
    to it."""
    client, db, settings = env
    project = make_project(client, settings, slug="ordering")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], assignee=viewer_id)
    stale_version = task["version"]
    moved = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
    submitted = task_action(client, settings, project["id"], moved, "submit", actor="viewer")

    # Both stale *and* ineligible: the task is `in_review`, so `submit` would be
    # `INVALID_TRANSITION` — but the version is checked first.
    response = _attempt(
        client,
        settings,
        "admin",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{submitted['id']}/submit",
        if_match=stale_version,
    )
    body = envelope(response, 412, code="VERSION_CONFLICT")
    assert body["error"]["details"]["current_version"] == submitted["version"]


# --------------------------------------------------------------------------- #
# 9.4 — the `task.accept` assertion the Reviews queue owes.
# --------------------------------------------------------------------------- #


def test_self_submitted_work_stays_visible_with_a_reason(env):
    """The actor submitted it, so they demonstrably can see it; hiding it would be
    theatre, and the screen needs to explain *why*."""
    client, db, settings = env
    project = make_project(client, settings, slug="self-submit")
    manager_id = user_id(db, "manager")
    add_member(client, settings, project["id"], manager_id, kind="manager")
    mine = make_task(client, settings, project["id"], title="Mine", assignee=manager_id)
    mine = patch_task(
        client, settings, project["id"], mine, {"status": "in_progress"}, actor="manager"
    )
    task_action(client, settings, project["id"], mine, "submit", actor="manager")
    theirs = make_task(client, settings, project["id"], title="Theirs", assignee=manager_id)
    theirs = patch_task(client, settings, project["id"], theirs, {"status": "in_progress"})
    # Submitted by somebody else, so this caller may accept it.
    task_action(client, settings, project["id"], theirs, "submit", actor="admin")

    queue = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "manager")), 200)
    rows = {row["task"]["title"]: row for row in queue["items"]}
    assert set(rows) == {"Mine", "Theirs"}
    assert state(rows["Mine"]["task"], "task.accept") == {
        "authorized": True,
        "eligible": False,
        "reason": "SELF_ACCEPTANCE_FORBIDDEN",
    }
    # And the write agrees.
    refused = _attempt(
        client,
        settings,
        "manager",
        "POST",
        f"{PREFIX}/{project['id']}/tasks/{rows['Mine']['task']['id']}/accept",
        if_match=rows["Mine"]["task"]["version"],
    )
    envelope(refused, 409, code="SELF_ACCEPTANCE_FORBIDDEN")
    # A different manager's submission is acceptable by this caller.
    assert state(rows["Theirs"]["task"], "task.accept") == {
        "authorized": True,
        "eligible": True,
        "reason": None,
    }
    assert (
        _attempt(
            client,
            settings,
            "manager",
            "POST",
            f"{PREFIX}/{project['id']}/tasks/{rows['Theirs']['task']['id']}/accept",
            if_match=rows["Theirs"]["task"]["version"],
        ).status_code
        == 200
    )


# --------------------------------------------------------------------------- #
# §4 — the status literal, the new filter, the summary and the submitters.
# --------------------------------------------------------------------------- #


def test_the_queue_compares_status_against_a_sql_literal(env):
    """`status = 'in_review'` must be an inlined SQL literal, not a bind parameter: under
    a *generic* prepared plan a bound `$1` is opaque, so PostgreSQL cannot prove a row
    satisfies `ix_delivery_tasks_review_queue`'s `WHERE status = 'in_review'` predicate
    and falls back to a scan plus sort."""
    client, db, settings = env
    actor = db.scalar(select(User).where(User.username == "admin"))
    statements = reviews_module.queue_statements(actor)
    assert statements, "the queue should expose its page and count statements"
    for statement in statements:
        compiled = statement.compile(db.get_bind())
        sql = str(compiled)
        assert "'in_review'" in sql, sql
        assert "in_review" not in {str(value) for value in compiled.params.values()}, (
            compiled.params
        )


@pytest.fixture
def queue_fixture(env):
    """Three projects the admin can review, one they cannot, with known waits."""
    from datetime import timedelta as _timedelta

    from backend.app.models import DeliveryTask

    client, db, settings = env
    viewer_id = user_id(db, "viewer")
    other_id = user_id(db, "viewer2")
    made = []
    for index, (slug, submitter, assignee) in enumerate(
        (
            ("queue-a", "viewer", viewer_id),
            ("queue-b", "viewer2", other_id),
            ("queue-c", "viewer", viewer_id),
        )
    ):
        project = make_project(client, settings, slug=slug)
        add_member(client, settings, project["id"], viewer_id)
        add_member(client, settings, project["id"], other_id)
        task = make_task(
            client, settings, project["id"], weight=index + 1, title=slug, assignee=assignee
        )
        task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
        task = task_action(client, settings, project["id"], task, "submit", actor=submitter)
        made.append((project, task))

    # Known ages: 0 days, 2 days and 10 days, so every bucket boundary is exercised.
    now = reviews_module.request_now(db)
    for (_project, task), days in zip(made, (0, 2, 10)):
        db.execute(
            DeliveryTask.__table__.update()
            .where(DeliveryTask.id == task["id"])
            .values(submitted_at=now - _timedelta(days=days, minutes=1))
        )
    db.commit()
    return client, db, settings, made


def test_the_summary_aggregates_the_whole_authorized_set(queue_fixture):
    client, db, settings, made = queue_fixture
    page = data_of(client.get(f"{REVIEWS}?limit=1", headers=headers(settings, "admin")), 200)
    whole = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "admin")), 200)
    # Independent of `limit`/`offset`: the one-row page reports the same summary.
    assert page["summary"] == whole["summary"]
    assert len(page["items"]) == 1 and len(whole["items"]) == 3

    summary = whole["summary"]
    assert summary["total_weight"] == 1 + 2 + 3
    assert summary["project_count"] == 3
    assert summary["self_submitted_count"] == 0
    assert summary["reopened_count"] == 0
    assert summary["oldest_submitted_at"] == whole["items"][0]["waiting_since"]
    # Three waits of ~0d, ~2d and ~10d: the median is the middle one.
    assert 2 * 86_400 <= summary["median_wait_seconds"] < 3 * 86_400
    assert [(row["key"], row["count"]) for row in summary["age_buckets"]] == [
        ("under_1d", 1),
        ("1d_to_3d", 1),
        ("3d_to_7d", 0),
        ("over_7d", 1),
    ]
    assert [row["min_seconds"] for row in summary["age_buckets"]] == [0, 86_400, 259_200, 604_800]
    assert [row["max_seconds"] for row in summary["age_buckets"]] == [
        86_400,
        259_200,
        604_800,
        None,
    ]


def test_the_median_averages_the_two_middle_values_on_an_even_count(queue_fixture):
    client, _db, settings, made = queue_fixture
    project, task = made[2]
    # Drop the oldest row, leaving two: the median is then the mean of both.
    read = _task_read(client, settings, project["id"], task["id"])
    task_action(client, settings, project["id"], read, "accept", actor="admin")
    summary = data_of(client.get(REVIEWS, headers=headers(settings, "admin")), 200)["summary"]
    assert summary["project_count"] == 2
    # ~0d and ~2d → ~1d.
    assert 86_000 <= summary["median_wait_seconds"] <= 87_000


def test_the_submitters_list_ignores_its_own_filter(queue_fixture):
    client, db, settings, _made = queue_fixture
    viewer_id = user_id(db, "viewer")
    other_id = user_id(db, "viewer2")
    whole = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "admin")), 200)
    assert [(row["user_id"], row["count"]) for row in whole["submitters"]] == [
        (viewer_id, 2),
        (other_id, 1),
    ]
    assert whole["submitters_total"] == 2
    assert all(
        set(row) == {"user_id", "username", "display_name", "count"} for row in whole["submitters"]
    )

    narrowed = data_of(
        client.get(
            f"{REVIEWS}?submitted_by_user_id={other_id}&limit=100", headers=headers(settings, "admin")
        ),
        200,
    )
    assert [row["task"]["submitted_by"]["user_id"] for row in narrowed["items"]] == [other_id]
    assert narrowed["total"] == 1
    assert narrowed["summary"]["project_count"] == 1
    # The picker still offers both, so the filter can be changed or cleared.
    assert {row["user_id"] for row in narrowed["submitters"]} == {viewer_id, other_id}
    assert narrowed["submitters_total"] == 2


def test_an_unknown_submitter_filter_is_an_empty_list(queue_fixture):
    client, db, settings, _made = queue_fixture
    unknown = data_of(
        client.get(f"{REVIEWS}?submitted_by_user_id=9999999", headers=headers(settings, "admin")), 200
    )
    assert unknown["items"] == [] and unknown["total"] == 0
    assert unknown["summary"]["median_wait_seconds"] is None
    assert unknown["summary"]["oldest_submitted_at"] is None
    # Out of the 32-bit id range is a validation error, not a silent empty list.
    envelope(
        client.get(
            f"{REVIEWS}?submitted_by_user_id=9999999999999", headers=headers(settings, "admin")
        ),
        422,
        code="VALIDATION_ERROR",
    )


def test_the_summary_and_submitters_exclude_unreviewable_projects(env):
    """The disclosure test: an aggregate must never count a row the caller could not see
    as an item."""
    client, db, settings = env
    viewer_id = user_id(db, "viewer")
    manager_id = user_id(db, "manager")
    mine = make_project(client, settings, slug="agg-mine")
    theirs = make_project(client, settings, slug="agg-theirs")
    for project in (mine, theirs):
        add_member(client, settings, project["id"], viewer_id)
        task = make_task(client, settings, project["id"], weight=5, assignee=viewer_id)
        task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
        task_action(client, settings, project["id"], task, "submit", actor="viewer")
    add_member(client, settings, mine["id"], manager_id, kind="manager")

    seen = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "manager")), 200)
    assert [row["project"]["id"] for row in seen["items"]] == [mine["id"]]
    assert seen["summary"]["project_count"] == 1
    assert seen["summary"]["total_weight"] == 5
    assert sum(row["count"] for row in seen["submitters"]) == 1
    assert seen["submitters_total"] == 1
    assert sum(row["count"] for row in seen["summary"]["age_buckets"]) == 1
    # The admin, who can review both, sees twice as much — so the restriction above is
    # the filter and not an empty fixture.
    everything = data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "admin")), 200)
    assert everything["summary"]["project_count"] == 2
    assert everything["summary"]["total_weight"] == 10


def test_the_reviews_queue_cost_is_still_independent_of_page_size(env, db_engine):
    client, db, settings = env
    viewer_id = user_id(db, "viewer")
    for index in range(6):
        project = make_project(client, settings, slug=f"cost2-{index}")
        add_member(client, settings, project["id"], viewer_id)
        milestone = make_milestone(client, settings, project["id"], title=f"M{index}")
        task = make_task(
            client,
            settings,
            project["id"],
            title=f"T{index}",
            assignee=viewer_id,
            milestone_id=milestone["id"],
        )
        advance_to_in_review(client, settings, project["id"], task, submitter="viewer")
    with QueryCounter(db_engine) as counter:
        data_of(client.get(f"{REVIEWS}?limit=1", headers=headers(settings, "admin")), 200)
        one = counter.count
        counter.count = 0
        data_of(client.get(f"{REVIEWS}?limit=100", headers=headers(settings, "admin")), 200)
        hundred = counter.count
    assert one == hundred, f"the queue went per-item: {one} vs {hundred}"


def test_capability_reads_add_no_per_item_cost(env, db_engine):
    """`allowed_actions` must not reintroduce the N+1 it exists to avoid: the task list
    and the portfolio still issue the same number of statements at page size 1 and 100."""
    client, db, settings = env
    project = make_project(client, settings, slug="caps-cost")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    for index in range(12):
        make_task(client, settings, project["id"], title=f"T{index}", assignee=viewer_id)
    with QueryCounter(db_engine) as counter:
        tasks_of(client, settings, project["id"], query="?limit=1")
        one = counter.count
        counter.count = 0
        tasks_of(client, settings, project["id"], query="?limit=100")
        hundred = counter.count
    assert one == hundred, f"task capabilities went per-item: {one} vs {hundred}"


# --------------------------------------------------------------------------- #
# §3.3 — the two derived progress fields.
# --------------------------------------------------------------------------- #


def test_by_status_is_always_all_four_statuses_in_order(env):
    client, db, settings = env
    project = make_project(client, settings, slug="by-status")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    # One committed `todo` of weight 4, one uncommitted `todo` of weight 6, and one
    # accepted committed task of weight 10.
    first = make_task(client, settings, project["id"], weight=4, title="A", assignee=viewer_id)
    commit_task(client, settings, project["id"], first)
    make_task(client, settings, project["id"], weight=6, title="B", assignee=viewer_id)
    third = make_task(client, settings, project["id"], weight=10, title="C", assignee=viewer_id)
    third = commit_task(client, settings, project["id"], third)
    third = patch_task(client, settings, project["id"], third, {"status": "in_progress"})
    third = task_action(client, settings, project["id"], third, "submit", actor="viewer")
    task_action(client, settings, project["id"], third, "accept", actor="admin")

    by_status = progress_of(client, settings, project["id"])["by_status"]
    assert [row["status"] for row in by_status] == list(DELIVERY_TASK_STATUSES)
    rows = {row["status"]: row for row in by_status}
    assert rows["todo"] == {
        "status": "todo",
        "task_count": 2,
        "weight": 10,
        "committed_weight": 4,
    }
    # A status with no tasks reports zeros rather than being omitted.
    assert rows["in_progress"] == {
        "status": "in_progress",
        "task_count": 0,
        "weight": 0,
        "committed_weight": 0,
    }
    assert rows["in_review"]["task_count"] == 0
    assert rows["accepted"] == {
        "status": "accepted",
        "task_count": 1,
        "weight": 10,
        "committed_weight": 10,
    }


def test_a_week_bucket_is_the_utc_week_not_the_servers_local_week():
    """The trend's buckets are ISO weeks **in UTC**, and an aware timestamp has to be
    converted before its date is taken.

    PostgreSQL returns `timestamptz` in the *server's* timezone, so for the hours of every
    day when the local date is already tomorrow, `accepted_at.date()` is a different day
    from `utc_now().date()` — the task lands in a week after the last published point and
    silently leaves the series, which is exactly the failure this pins (seen live on PG17
    at 00:07 +03:00 on 2026-12-28, 21:07 UTC on the 27th).
    """
    from datetime import datetime, timedelta, timezone

    from backend.app.platform.delivery.tasks import _iso_week_start

    plus_three = timezone(timedelta(hours=3))
    # Monday 00:30 +03:00 is still Sunday 21:30 UTC, so its ISO week starts the *previous*
    # Monday. Taking the local date would answer the 28th and shift the bucket a week on.
    assert _iso_week_start(datetime(2026, 12, 28, 0, 30, tzinfo=plus_three)) == __import__(
        "datetime"
    ).date(2026, 12, 21)
    # The same instant expressed as UTC, and the naive UTC value SQLite stores, must agree.
    assert _iso_week_start(datetime(2026, 12, 27, 21, 30, tzinfo=timezone.utc)) == _iso_week_start(
        datetime(2026, 12, 27, 21, 30)
    ) == _iso_week_start(datetime(2026, 12, 28, 0, 30, tzinfo=plus_three))


def test_the_accepted_trend_ends_at_the_ratio_and_a_reopen_empties_it(env):
    client, db, settings = env
    project = make_project(client, settings, slug="trend")
    viewer_id = user_id(db, "viewer")
    add_member(client, settings, project["id"], viewer_id)
    task = make_task(client, settings, project["id"], weight=7, assignee=viewer_id)
    task = commit_task(client, settings, project["id"], task)
    task = patch_task(client, settings, project["id"], task, {"status": "in_progress"})
    task = task_action(client, settings, project["id"], task, "submit", actor="viewer")
    task = task_action(client, settings, project["id"], task, "accept", actor="admin")

    progress = progress_of(client, settings, project["id"])
    trend = progress["accepted_trend"]
    assert trend, "a project created this week still has one point"
    assert len(trend) <= 12
    # The window never starts before the week the project was created in, and the last
    # point equals the accepted committed weight in `ratio`.
    assert trend[-1]["accepted_weight"] == progress["ratio"]["numerator"] == 7
    assert [point["week_start"] for point in trend] == sorted(
        point["week_start"] for point in trend
    )
    # Mondays only.
    from datetime import date as _date

    for point in trend:
        assert _date.fromisoformat(point["week_start"]).weekday() == 0

    # A reopen clears `accepted_at`, so the task leaves the **whole** series, not just
    # the week it was reopened in.
    read = _task_read(client, settings, project["id"], task["id"])
    task_action(client, settings, project["id"], read, "reopen", body={"reason": "more work"})
    after = progress_of(client, settings, project["id"])
    assert all(point["accepted_weight"] == 0 for point in after["accepted_trend"])
    assert after["ratio"]["numerator"] == 0


def test_progress_derived_fields_cost_no_extra_query(env, db_engine):
    """`by_status` and `accepted_trend` come from the scan `/progress` already runs."""
    client, db, settings = env
    project = make_project(client, settings, slug="trend-cost")
    for index in range(10):
        task = make_task(client, settings, project["id"], weight=2, title=f"T{index}")
        commit_task(client, settings, project["id"], task)
    with QueryCounter(db_engine) as counter:
        progress_of(client, settings, project["id"])
        many = counter.count
    small = make_project(client, settings, slug="trend-cost-small")
    with QueryCounter(db_engine) as counter:
        progress_of(client, settings, small["id"])
        few = counter.count
    assert many == few, f"progress went per-task: {many} vs {few}"


# --------------------------------------------------------------------------- #
# 9.13 — the contract snapshot carries the capability shapes.
# --------------------------------------------------------------------------- #


def test_the_snapshot_publishes_capabilities_as_required_properties():
    """r5 minor 2: a string-keyed dict types the *values* but leaves arbitrary keys valid,
    so a removed or renamed key would not be a compile error in `web/`. Every capability
    is therefore an explicit **required** property under its dotted wire name."""
    import json
    from pathlib import Path

    snapshot = json.loads(
        (Path(__file__).resolve().parents[2] / "contracts" / "openapi.json").read_text()
    )
    schemas = snapshot["components"]["schemas"]
    for name, expected in (
        ("PortfolioActions", PORTFOLIO_KEYS),
        ("ProjectActions", PROJECT_KEYS),
        ("MilestoneActions", MILESTONE_KEYS),
        ("MemberActions", MEMBER_KEYS),
        ("TaskActions", TASK_KEYS),
        ("RepoLinkActions", REPO_LINK_KEYS),
        ("IconActions", ICON_KEYS),
    ):
        schema = schemas[name]
        assert set(schema["properties"]) == expected, name
        # Required, not optional: that is what makes a dropped key fail a type-check.
        assert set(schema["required"]) == expected, name
        assert schema.get("additionalProperties") is False, name
    # `ActionState` keeps its three fields and the coded `reason`.
    assert set(schemas["ActionState"]["properties"]) == {"authorized", "eligible", "reason"}
    assert "/api/v1/platform/reviews" in snapshot["paths"]
    # §7: the icon routes and the codes they surface are part of the published contract.
    icon_path_item = snapshot["paths"]["/api/v1/platform/projects/{project_id}/icon"]
    assert set(icon_path_item) >= {"get", "put", "delete"}
    assert icon_path_item["get"]["responses"]["200"]["content"]["image/png"]
    codes = set(schemas["DeliveryErrorBody"]["properties"]["code"]["enum"])
    assert {
        "ICON_EMPTY",
        "ICON_TOO_LARGE",
        "ICON_UNSUPPORTED_FORMAT",
        "ICON_INVALID_IMAGE",
        "ICON_DIMENSIONS_EXCEEDED",
        "ICON_ANIMATED",
    } <= codes
    for name in ("IconOut", "IconDetail", "IconUploaded"):
        assert name in schemas, name
    for name in ("ReviewSummary", "AgeBucket", "SubmitterRef", "StatusBreakdown", "AcceptedTrendPoint"):
        assert name in schemas, name


#: The one field a W5 read model may publish without requiring it: `repo_link` is a **W4**
#: field, and tightening a W4 response shape is not this wave's to make. Every other
#: property of every model reachable from a W5 read's `data` must be required.
READ_MODEL_OPTIONAL_EXCEPTIONS = {("ProjectDetail", "repo_link")}

#: Where the walk starts: the reads this lane owns. A write's `responses` are declared for
#: documentation and share their models with these, so starting from the GETs is both the
#: narrower and the honest definition of "read model".
READ_PREFIXES = ("/api/v1/platform/projects", "/api/v1/platform/reviews")


def _snapshot() -> dict:
    import json
    from pathlib import Path

    return json.loads(
        (Path(__file__).resolve().parents[2] / "contracts" / "openapi.json").read_text()
    )


def _refs(node) -> set[str]:
    """Every `#/components/schemas/X` name reachable from one schema node."""
    found: set[str] = set()
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            found.add(ref.rsplit("/", 1)[1])
        for value in node.values():
            found |= _refs(value)
    elif isinstance(node, list):
        for value in node:
            found |= _refs(value)
    return found


def read_model_names(snapshot: dict) -> set[str]:
    """Every model reachable from the `data` of a W5 read's 200 response.

    Starting at `data` rather than at the envelope is deliberate: `Envelope.meta` and
    `error` keep their defaults by design, and the envelope is not a read model.
    """
    schemas = snapshot["components"]["schemas"]
    roots: set[str] = set()
    for path, operations in snapshot["paths"].items():
        if not path.startswith(READ_PREFIXES):
            continue
        response = operations.get("get", {}).get("responses", {}).get("200", {})
        schema = response.get("content", {}).get("application/json", {}).get("schema")
        if schema is None:  # `GET /icon` serves `image/png`, not an envelope.
            continue
        for envelope in _refs(schema):
            data = schemas[envelope].get("properties", {}).get("data")
            roots |= _refs(data) if data is not None else set()
    assert roots, "the walk found no read payload models"

    seen: set[str] = set()
    queue = list(roots)
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        queue.extend(_refs(schemas[name]) - seen)
    return seen


def test_every_property_of_every_read_model_is_required():
    """**Derived, not enumerated.** The hand-written list this replaces missed
    `ReopenedTask.task_title` and `ReviewList.submitters_total` — a list of fields to check
    is one more thing to keep in step, and it fails open. This walks the snapshot from each
    read's `data` and demands that every property of every model it reaches appears in that
    model's `required`, so a newly added field with a default fails on its own.

    A field the server builds on every code path must be required: a default generates as
    `field?: T`, which asks `web/` to narrow a value that is never absent and turns a
    server that stopped sending it into a silent `undefined` rather than a compile error.
    "Required" is about the key — a nullable field stays `T | null`.
    """
    snapshot = _snapshot()
    schemas = snapshot["components"]["schemas"]
    offenders: list[tuple[str, str]] = []
    checked = 0
    for name in sorted(read_model_names(snapshot)):
        schema = schemas[name]
        properties = set(schema.get("properties", {}))
        if not properties:  # enums, plain dicts
            continue
        checked += 1
        optional = properties - set(schema.get("required", []))
        offenders.extend(
            (name, field)
            for field in sorted(optional)
            if (name, field) not in READ_MODEL_OPTIONAL_EXCEPTIONS
        )
    assert checked > 10, f"only {checked} read models walked; the traversal is too narrow"
    assert not offenders, f"optional properties on read models: {offenders}"


def test_the_only_tolerated_optional_read_field_is_still_the_w4_one():
    """The exception list is itself asserted, so it cannot quietly grow: every entry must
    name a property that really is optional today, and `repo_link` must really be in a
    model the walk reaches."""
    snapshot = _snapshot()
    schemas = snapshot["components"]["schemas"]
    reachable = read_model_names(snapshot)
    for model, field in READ_MODEL_OPTIONAL_EXCEPTIONS:
        assert model in reachable, model
        schema = schemas[model]
        assert field in schema["properties"], (model, field)
        assert field not in set(schema.get("required", [])), (
            f"{model}.{field} is required now — drop it from the exception list"
        )

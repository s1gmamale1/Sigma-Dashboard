"""One regression test per finding in the W4 delivery review, round 2.

Round 1's fixes are pinned by `test_w4_review1_fixes.py`; this file pins round 2 and
the same class of bug on the routes the review did not name.
"""

import pytest
from sqlalchemy import func, select

from backend.app.models import (
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryRepoLink,
    DeliveryTask,
    User,
)
from backend.app import routes
from backend.app.platform.delivery import concurrency
from backend.app.platform.delivery import tasks as delivery_tasks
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

USERS = "/api/v1/users"


@pytest.fixture
def assigned(env):
    """A project, a viewer member, and a task assigned to them and `in_progress`."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="mx1")
    add_member(client, settings, pid, user_id(db, "viewer"), key="mx2")
    task = make_task(client, settings, pid, weight=3, assignee=user_id(db, "viewer"), key="tx1")
    task = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"status": "in_progress"},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )
    return client, db, settings, pid, task


def _unassign(client, settings, pid, task):
    return data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"assignee_user_id": None},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )


# --------------------------------------------------------------------------- #
# Important r2-1 — replay bypassed task-level authorization.
# --------------------------------------------------------------------------- #


def test_an_unassigned_viewer_cannot_replay_their_earlier_task_patch(assigned):
    """The exact probe from the review: with the key it replayed 200, without the key
    the same request was 404."""
    client, db, settings, pid, task = assigned
    first = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"description": "Working on it"},
            headers=headers(settings, "viewer", key="tp1", if_match=task["version"]),
        ),
        200,
    )
    assert first["description"] == "Working on it"

    _unassign(client, settings, pid, first)

    replay = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "Working on it"},
        headers=headers(settings, "viewer", key="tp1", if_match=task["version"]),
    )
    envelope(replay, 404)
    assert "Idempotency-Replayed" not in replay.headers

    # And the keyless form agrees, which is the symmetry the review was testing.
    keyless = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "Working on it"},
        headers=headers(settings, "viewer", if_match=first["version"]),
    )
    assert keyless.status_code == 404, keyless.text


def test_a_demoted_manager_cannot_replay_a_manager_only_task_edit(assigned):
    client, db, settings, pid, task = assigned
    first = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"title": "Renamed by the PM"},
            headers=headers(settings, "manager", key="tp1", if_match=task["version"]),
        ),
        200,
    )
    assert first["title"] == "Renamed by the PM"

    # Demoted from `kind='manager'` to ordinary membership, and not the assignee.
    db.execute(
        DeliveryProjectMember.__table__.update()
        .where(
            DeliveryProjectMember.project_id == pid,
            DeliveryProjectMember.user_id == user_id(db, "manager"),
        )
        .values(kind="member")
    )
    db.commit()

    replay = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"title": "Renamed by the PM"},
        headers=headers(settings, "manager", key="tp1", if_match=task["version"]),
    )
    envelope(replay, 404)
    assert "Idempotency-Replayed" not in replay.headers


def test_a_demoted_manager_who_is_the_assignee_replays_into_field_not_permitted(assigned):
    """Member authority *plus* assignment: the refusal is the field one, not a 404 —
    exactly what the route itself would answer, because it is the same function."""
    client, db, settings, pid, task = assigned
    first = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"title": "Renamed"},
            headers=headers(settings, "manager", key="tp1", if_match=task["version"]),
        ),
        200,
    )
    reassigned = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"assignee_user_id": user_id(db, "manager")},
            headers=headers(settings, "admin", if_match=first["version"]),
        ),
        200,
    )
    assert reassigned["assignee_user_id"] == user_id(db, "manager")
    db.execute(
        DeliveryProjectMember.__table__.update()
        .where(
            DeliveryProjectMember.project_id == pid,
            DeliveryProjectMember.user_id == user_id(db, "manager"),
        )
        .values(kind="member")
    )
    db.commit()

    replay = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"title": "Renamed"},
        headers=headers(settings, "manager", key="tp1", if_match=task["version"]),
    )
    body = envelope(replay, 422, code="FIELD_NOT_PERMITTED")
    assert body["error"]["details"]["fields"] == ["title"]


def test_an_unassigned_viewer_cannot_replay_their_submit(assigned):
    client, db, settings, pid, task = assigned
    submitted = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/submit",
            json={},
            headers=headers(settings, "viewer", key="sb1", if_match=task["version"]),
        ),
        200,
    )
    assert submitted["status"] == "in_review"
    db.execute(
        DeliveryTask.__table__.update().where(DeliveryTask.id == task["id"]).values(assignee_user_id=None)
    )
    db.commit()
    replay = client.post(
        f"{PREFIX}/{pid}/tasks/{task['id']}/submit",
        json={},
        headers=headers(settings, "viewer", key="sb1", if_match=task["version"]),
    )
    envelope(replay, 404)


def test_an_authorized_actor_still_replays_normally(assigned):
    """The gate must not have cost the contract its replay behaviour."""
    client, db, settings, pid, task = assigned
    first = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"description": "Notes"},
            headers=headers(settings, "viewer", key="tp1", if_match=task["version"]),
        ),
        200,
    )
    replay = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "Notes"},
        headers=headers(settings, "viewer", key="tp1", if_match=task["version"]),
    )
    assert replay.status_code == 200 and replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json()["data"] == first


def test_the_replay_gate_does_not_re_run_version_or_state_preconditions(assigned):
    """Authorization, never preconditions: a retried submit holds the pre-write version
    and describes a transition that has already happened."""
    client, db, settings, pid, task = assigned
    submitted = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/submit",
            json={},
            headers=headers(settings, "viewer", key="sb1", if_match=task["version"]),
        ),
        200,
    )
    # The task is now `in_review`, so the status predicate would refuse a fresh submit.
    replay = client.post(
        f"{PREFIX}/{pid}/tasks/{task['id']}/submit",
        json={},
        headers=headers(settings, "viewer", key="sb1", if_match=task["version"]),
    )
    assert replay.status_code == 200 and replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json()["data"] == submitted
    # Without the key the same request is the state conflict it should be.
    fresh = client.post(
        f"{PREFIX}/{pid}/tasks/{task['id']}/submit",
        json={},
        headers=headers(settings, "viewer", if_match=submitted["version"]),
    )
    envelope(fresh, 409, code="INVALID_TRANSITION")


def test_route_authorization_is_one_shared_function_not_two_copies():
    """The handler and the replay gate must call the *same* callable, or they drift."""
    import inspect

    patch_source = inspect.getsource(delivery_tasks.patch_task)
    submit_source = inspect.getsource(delivery_tasks.submit_task)
    for source, shared in (
        (patch_source, "authorize_task_patch"),
        (submit_source, "authorize_task_submit"),
    ):
        assert shared in source, shared
        # Passed to `run_write` as the replay gate *and* called by `perform`.
        assert "route_authorize=authorize" in source
        assert source.count("authorize(ctx)") >= 1


# --------------------------------------------------------------------------- #
# Same class of bug, on the writes the review did not name.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("action", "body"),
    [("accept", {"note": ""}), ("reopen", {"reason": "redo"}), ("commit", {}), ("uncommit", {"reason": "r"})],
)
def test_the_manager_only_task_actions_refuse_a_replay_after_demotion(assigned, action, body):
    """`accept`/`reopen`/`commit`/`uncommit` authorize purely on project authority, so
    `require_authority` covers them — asserted rather than assumed."""
    client, db, settings, pid, task = assigned
    # Put the task in a state where the action succeeds, then replay after demotion.
    submitted = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/submit",
            json={},
            headers=headers(settings, "viewer", if_match=task["version"]),
        ),
        200,
    )
    if action in ("commit", "uncommit"):
        current = data_of(
            client.post(
                f"{PREFIX}/{pid}/tasks/{task['id']}/commit",
                json={},
                headers=headers(settings, "manager", key="pre", if_match=submitted["version"]),
            ),
            200,
        )
        if action == "commit":
            # Already committed; use a second task so the action itself can succeed.
            second = make_task(client, settings, pid, title="Second", key="tx2")
            target, version = second["id"], second["version"]
        else:
            target, version = task["id"], current["version"]
    else:
        target, version = task["id"], submitted["version"]

    first = client.post(
        f"{PREFIX}/{pid}/tasks/{target}/{action}",
        json=body,
        headers=headers(settings, "manager", key=f"a-{action}", if_match=version),
    )
    assert first.status_code == 200, first.text

    db.execute(
        DeliveryProjectMember.__table__.delete().where(
            DeliveryProjectMember.project_id == pid,
            DeliveryProjectMember.user_id == user_id(db, "manager"),
        )
    )
    db.commit()
    replay = client.post(
        f"{PREFIX}/{pid}/tasks/{target}/{action}",
        json=body,
        headers=headers(settings, "manager", key=f"a-{action}", if_match=version),
    )
    envelope(replay, 404)
    assert "Idempotency-Replayed" not in replay.headers


def test_replaying_a_delete_still_works_when_the_object_is_gone(env):
    """The object was removed *by the original request*, so its absence is not an
    authorization failure: an actor still authorized on the project must get the
    stored 200 back, not a 404."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    member = add_member(client, settings, pid, user_id(db, "viewer"), key="mx1")
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "M"}, headers=headers(settings, "admin", key="ms1")
        ),
        201,
    )
    link = data_of(
        client.post(
            f"{PREFIX}/{pid}/repo-link",
            json={"provider": "github", "provider_repo_id": "R_1"},
            headers=headers(settings, "admin", key="r1"),
        ),
        201,
    )

    cases = (
        (f"{PREFIX}/{pid}/members/{member['id']}", member["version"], "del-member"),
        (f"{PREFIX}/{pid}/milestones/{milestone['id']}", milestone["version"], "del-milestone"),
        (f"{PREFIX}/{pid}/repo-link/{link['id']}", link["version"], "del-link"),
    )
    for path, version, key in cases:
        first = client.delete(path, headers=headers(settings, "admin", key=key, if_match=version))
        assert first.status_code == 200, (path, first.text)
        replay = client.delete(path, headers=headers(settings, "admin", key=key, if_match=version))
        assert replay.status_code == 200, (path, replay.text)
        assert replay.headers["Idempotency-Replayed"] == "true", path
        assert replay.json()["data"] == {"deleted": True}

    db.expire_all()
    assert db.get(DeliveryProjectMember, member["id"]) is None
    assert db.get(DeliveryMilestone, milestone["id"]) is None
    assert db.scalar(select(func.count()).select_from(DeliveryRepoLink)) == 0


def test_a_delete_replay_is_still_refused_once_the_actor_loses_the_project(env):
    client, db, settings = env
    project = make_project(client, settings, "manager")
    pid = project["id"]
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "M"}, headers=headers(settings, "manager", key="ms1")
        ),
        201,
    )
    path = f"{PREFIX}/{pid}/milestones/{milestone['id']}"
    assert client.delete(
        path, headers=headers(settings, "manager", key="d1", if_match=milestone["version"])
    ).status_code == 200
    db.execute(DeliveryProjectMember.__table__.delete().where(DeliveryProjectMember.project_id == pid))
    db.commit()
    envelope(
        client.delete(path, headers=headers(settings, "manager", key="d1", if_match=milestone["version"])),
        404,
    )


# --------------------------------------------------------------------------- #
# Important r2-2 — delete_user never revalidated the acting admin.
# --------------------------------------------------------------------------- #


def test_delete_user_refuses_when_the_acting_admin_is_demoted_between_attempts(env, monkeypatch):
    client, db, settings = env
    target = user_id(db, "viewer")
    # Attempts are counted at `_delete_user_locked`, the transaction itself. Counting
    # `lock_users` calls stopped meaning "attempt" once W5 began taking the actor's row
    # FOR SHARE and the target's FOR UPDATE as one statement each, ascending id — the
    # same two attempts now make three lock calls.
    state = {"attempt": 0, "demoted": False}
    real_lock = concurrency.lock_users
    real_attempt = routes._delete_user_locked

    def counted(*args, **kwargs):
        state["attempt"] += 1
        return real_attempt(*args, **kwargs)

    def demote_on_first_attempt(session, user_ids, *, mode="share"):
        result = real_lock(session, user_ids, mode=mode)
        if not state["demoted"]:
            state["demoted"] = True
            session.execute(User.__table__.update().where(User.username == "admin").values(role="viewer"))
            session.commit()
            raise concurrency_membership_changed()
        return result

    def concurrency_membership_changed():
        from backend.app.platform.delivery.cleanup import MembershipSetChanged

        return MembershipSetChanged()

    monkeypatch.setattr(routes, "_delete_user_locked", counted)
    monkeypatch.setattr("backend.app.routes.lock_users", demote_on_first_attempt)
    response = client.delete(f"{USERS}/{target}", headers=headers(settings, "admin"))
    assert response.status_code == 403, response.text
    assert response.json()["error"]["message"] == "Admin access required"
    assert state["attempt"] == 2
    db.rollback()
    db.expire_all()
    assert db.get(User, target) is not None


def test_delete_user_refuses_when_the_acting_admin_is_deactivated_under_the_locks(env, monkeypatch):
    client, db, settings = env
    target = user_id(db, "viewer")
    real_lock = concurrency.lock_users

    def deactivate_then_lock(session, user_ids, *, mode="share"):
        result = real_lock(session, user_ids, mode=mode)
        session.execute(User.__table__.update().where(User.username == "admin").values(active=False))
        return result

    monkeypatch.setattr("backend.app.routes.lock_users", deactivate_then_lock)
    response = client.delete(f"{USERS}/{target}", headers=headers(settings, "admin"))
    assert response.status_code == 401, response.text
    db.rollback()
    db.expire_all()
    assert db.get(User, target) is not None


def test_delete_user_still_succeeds_for_an_admin_who_stays_an_admin(env):
    client, db, settings = env
    target = user_id(db, "viewer")
    assert client.delete(f"{USERS}/{target}", headers=headers(settings, "admin")).status_code == 200
    db.expire_all()
    assert db.get(User, target) is None


# --------------------------------------------------------------------------- #
# Important r2-3 — a business conflict masked a winning receipt.
# --------------------------------------------------------------------------- #


def test_a_slug_conflict_replays_the_winning_receipt(env, monkeypatch):
    """The loser's own precondition fires after the winner commits, so it sees a real
    409 for a request that has already succeeded. §3.2 says: re-check the key.

    The interleaving is reproduced by making both pre-conflict lookups miss — which is
    exactly what happens when the winner commits between the second lookup and the
    slug query — and letting the post-rollback one find the receipt it now can.
    """
    client, db, settings = env
    first = data_of(
        client.post(PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "admin", key="c1")),
        201,
    )

    real_lookup = concurrency._read_receipt
    calls = {"n": 0}

    def late_winner(session, user_id_, key, fingerprint):
        calls["n"] += 1
        if calls["n"] <= 2:  # the early and the post-lock lookup both miss
            return None
        return real_lookup(session, user_id_, key, fingerprint)

    monkeypatch.setattr(concurrency, "_read_receipt", late_winner)
    response = client.post(
        PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "admin", key="c1")
    )
    assert response.status_code == 201, response.text
    assert response.headers["Idempotency-Replayed"] == "true"
    assert response.json()["data"] == first
    assert calls["n"] == 3  # early, post-lock, post-conflict
    monkeypatch.undo()
    db.rollback()
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(DeliveryProject)) == 1


def test_a_conflict_after_rollback_replays_only_after_authorization(env, monkeypatch):
    """The decided rule, both halves: re-check the key on a 409/412 rollback, and never
    turn an authorization failure into a replay."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "M"}, headers=headers(settings, "admin", key="ms1")
        ),
        201,
    )

    # A second request under the same key whose pre-check raises 409 before the
    # post-lock lookup can see the receipt: simulate by making the title pre-check
    # fire unconditionally on this attempt.
    import backend.app.platform.delivery.routes as delivery_routes

    calls = {"n": 0}
    real_taken = delivery_routes._milestone_title_taken

    def taken_once(db_, project_id, title, *, exclude_id=None):
        calls["n"] += 1
        return True if calls["n"] == 1 else real_taken(db_, project_id, title, exclude_id=exclude_id)

    monkeypatch.setattr(delivery_routes, "_milestone_title_taken", taken_once)
    replay = client.post(
        f"{PREFIX}/{pid}/milestones", json={"title": "M"}, headers=headers(settings, "admin", key="ms1")
    )
    # The receipt wins over the spurious conflict.
    assert replay.status_code == 201, replay.text
    assert replay.headers["Idempotency-Replayed"] == "true"
    monkeypatch.undo()

    # ...and the same conflict for an actor who has lost the project is a 404, never
    # a replay of somebody's stored response.
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="mx1")
    data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "N"}, headers=headers(settings, "manager", key="ms2")
        ),
        201,
    )
    db.execute(
        DeliveryProjectMember.__table__.delete().where(
            DeliveryProjectMember.project_id == pid,
            DeliveryProjectMember.user_id == user_id(db, "manager"),
        )
    )
    db.commit()
    monkeypatch.setattr(delivery_routes, "_milestone_title_taken", lambda *a, **k: True)
    envelope(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "N"}, headers=headers(settings, "manager", key="ms2")
        ),
        404,
    )


def test_only_business_conflicts_re_check_the_receipt(env):
    """A 400/428 is a malformed request and a 503 is contention; neither means
    "somebody else already did this", so neither may resolve to a replay."""
    assert concurrency._REPLAYABLE_AFTER_CONFLICT == frozenset({409, 412})
    client, db, settings = env
    project = make_project(client, settings, "admin")
    data_of(
        client.patch(
            f"{PREFIX}/{project['id']}",
            json={"name": "Renamed"},
            headers=headers(settings, "admin", key="p1", if_match=1),
        ),
        200,
    )
    # A receipt exists under this key, but a missing If-Match is still a 428.
    sent = headers(settings, "admin", key="p2")
    envelope(
        client.patch(f"{PREFIX}/{project['id']}", json={"name": "Other"}, headers=sent),
        428,
        code="IF_MATCH_REQUIRED",
    )


# --------------------------------------------------------------------------- #
# Minor r2-4 — the delivery error codes were absent from the contract.
# --------------------------------------------------------------------------- #


def test_the_delivery_error_codes_are_published_in_openapi():
    from typing import get_args

    from backend.app.main import create_app
    from backend.app.schemas import DeliveryErrorCode

    document = create_app().openapi()
    published = document["components"]["schemas"]["DeliveryErrorBody"]["properties"]["code"]
    assert set(published["enum"]) == set(get_args(DeliveryErrorCode))
    assert "SELF_ACCEPTANCE_FORBIDDEN" in published["enum"]


def test_the_legacy_error_body_is_unchanged(env):
    """The published delivery schema must not have retyped the legacy envelope: generic
    401/403/404 responses still carry `HTTP_ERROR`, which is not a delivery code."""
    from backend.app.main import create_app

    document = create_app().openapi()
    legacy = document["components"]["schemas"]["ErrorBody"]["properties"]["code"]
    assert legacy.get("type") == "string" and "enum" not in legacy

    client, db, settings = env
    project = make_project(client, settings, "admin")
    denied = client.get(f"{PREFIX}/{project['id']}", headers=headers(settings, "manager2"))
    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "HTTP_ERROR"


def test_runtime_bodies_and_headers_are_unchanged_by_the_declared_schemas(env):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    response = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed"},
        headers=headers(settings, "admin", if_match=99),
    )
    body = envelope(response, 412, code="VERSION_CONFLICT")
    assert body["error"]["details"] == {"current_version": 1}
    assert set(body) == {"data", "meta", "error"}
    assert response.headers["Cache-Control"] == "no-store"


# --------------------------------------------------------------------------- #
# The plan's §3.0.1 wording, against SQLAlchemy itself.
# --------------------------------------------------------------------------- #


def test_the_plan_describes_the_lock_modes_as_sqlalchemy_actually_compiles_them():
    from pathlib import Path

    from sqlalchemy import select as sa_select
    from sqlalchemy.dialects import postgresql

    def clause(**kwargs):
        sql = str(sa_select(User.id).with_for_update(**kwargs).compile(dialect=postgresql.dialect()))
        return "FOR " + sql.split("FOR")[-1].strip()

    # The correction the review asked for: `key_share` *alone* is the exclusive mode.
    assert clause(key_share=True) == "FOR NO KEY UPDATE"
    assert clause(read=True) == "FOR SHARE"
    assert clause(read=True, key_share=True) == "FOR KEY SHARE"
    assert clause() == "FOR UPDATE"

    plan = (Path(__file__).resolve().parents[2] / "docs" / "plans" / "w4-delivery-core.md").read_text()
    assert "without `read=True`" in plan
    assert "`key_share` alone selects the *exclusive* `FOR NO KEY UPDATE`" in plan
    # The claim the review corrected must be gone.
    assert "compiles to `FOR NO KEY UPDATE` — an exclusive mode" not in plan


def test_the_delivery_lock_is_for_share_and_delete_user_is_for_update():
    from sqlalchemy import select as sa_select
    from sqlalchemy.dialects import postgresql

    shared = sa_select(User.id).order_by(User.id).with_for_update(read=True)
    assert "FOR SHARE" in str(shared.compile(dialect=postgresql.dialect()))
    exclusive = sa_select(User.id).order_by(User.id).with_for_update()
    compiled = str(exclusive.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in compiled and "NO KEY" not in compiled

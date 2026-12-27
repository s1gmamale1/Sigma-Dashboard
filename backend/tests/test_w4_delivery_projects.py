"""W4 delivery stage 1: projects, members, milestones — contract, headers, locks.

Synthetic accounts and an isolated database only. Every assertion here is about
observable behaviour: the `{data, meta, error}` envelope, the stable `error.code`,
the `ETag`/`If-Match`/`Idempotency-Key` protocol, the generic 404 for anything the
actor may not see, and the lock/retry behaviour of the write transaction (§3).
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.app import permissions, ratelimit
from backend.app.config import Settings, get_settings
from backend.app.db import get_db
from backend.app.main import create_app
from backend.app.models import (
    AuditLog,
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectMember,
    IdempotencyRecord,
    User,
)
from backend.app.platform.delivery import concurrency
from backend.app.platform.delivery import routes as delivery_routes
from backend.tests.conftest import PASSWORD_HASH, user_headers

PREFIX = "/api/v1/platform/projects"


def envelope(response, status_code, *, code=None, message=None):
    """The exact envelope contract. Unlike the shared helper, coded delivery errors
    are allowed to carry `error.details` — that is the whole point of having them."""
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"data", "meta", "error"}
    assert isinstance(body["meta"], dict)
    if status_code < 300:
        assert body["error"] is None
        assert body["data"] is not None
    else:
        assert body["data"] is None
        error = body["error"]
        assert set(error) == {"code", "message", "details"}
        assert error["code"] == (code or "HTTP_ERROR")
        if message is not None:
            assert error["message"] == message
    return body


@pytest.fixture
def env(db_engine):
    settings = Settings(
        _env_file=None, jwt_secret="synthetic-w4-jwt-signing-key-1234567",
        viper_token="synthetic-w4-ingest-key", session_cookie_secure=False,
        sheet_sync_enabled=False, google_credentials_path=None,
        frontend_dist_path="/nonexistent-w4-frontend", hq_control_creds_path="",
    )
    application = create_app()
    with Session(db_engine) as db:
        db.add_all([
            User(username=name, display_name=name.title(), role=role, password_hash=PASSWORD_HASH)
            for name, role in (
                ("admin", "admin"), ("manager", "manager"), ("viewer", "viewer"),
                ("manager2", "manager"), ("viewer2", "viewer"), ("inactive", "viewer"),
            )
        ])
        db.commit()
        db.execute(
            User.__table__.update().where(User.username == "inactive").values(active=False)
        )
        db.commit()
        application.dependency_overrides[get_db] = lambda: db
        application.dependency_overrides[get_settings] = lambda: settings
        ratelimit.reset()
        client = TestClient(application)  # No lifespan: never initialize the runtime DB.
        try:
            yield client, db, settings
        finally:
            client.close()
            application.dependency_overrides.clear()


def headers(settings, username, *, key=None, if_match=None):
    sent = user_headers(settings, username)
    if key is not None:
        sent["Idempotency-Key"] = key
    if if_match is not None:
        sent["If-Match"] = if_match if isinstance(if_match, str) else f'"{if_match}"'
    return sent


def user_id(db, username):
    return db.scalar(select(User.id).where(User.username == username))


def make_project(client, settings, username="manager", *, slug="alpha", key="k-create"):
    response = client.post(
        PREFIX, json={"slug": slug, "name": slug.title()}, headers=headers(settings, username, key=key)
    )
    return envelope(response, 201)["data"], response


# --------------------------------------------------------------------------- #
# Area map (§4.1)
# --------------------------------------------------------------------------- #


def test_projects_area_is_in_the_single_role_map():
    assert "projects" in permissions.PLATFORM_AREAS
    for role, write in (("admin", True), ("manager", True), ("viewer", False)):
        assert permissions.can_access_area(role, "projects") is True
        assert permissions.can_access_area(role, "projects", write=True) is write
        assert permissions.areas_for_role(role)["projects"] == {"read": True, "write": write}
    assert permissions.can_access_area("unknown", "projects") is False


def test_viewer_write_route_is_generic_404_not_403(env):
    client, _, settings = env
    response = client.post(
        PREFIX, json={"slug": "beta", "name": "Beta"}, headers=headers(settings, "viewer", key="k1")
    )
    envelope(response, 404, message="Not found")


def test_viper_token_alone_never_authenticates_a_delivery_route(env):
    client, _, settings = env
    response = client.get(PREFIX, headers={"X-Viper-Token": settings.viper_token})
    assert response.status_code == 401, response.text


# --------------------------------------------------------------------------- #
# Create (§3.0.3, §5.3)
# --------------------------------------------------------------------------- #


def test_create_project_makes_creator_a_manager_and_audits_in_one_transaction(env):
    client, db, settings = env
    data, response = make_project(client, settings)
    assert response.headers["ETag"] == f'"{data["version"]}"'
    assert "Idempotency-Replayed" not in response.headers
    assert response.headers["Cache-Control"] == "no-store"
    assert "ETag" in response.headers["Access-Control-Expose-Headers"]
    assert data["version"] == 1 and data["status"] == "active" and data["archived_at"] is None
    assert "write_seq" not in data  # internal lock, never serialized

    member = db.scalar(select(DeliveryProjectMember).where(DeliveryProjectMember.project_id == data["id"]))
    assert member is not None and member.kind == "manager"
    assert member.user_id == user_id(db, "manager")
    row = db.scalar(select(AuditLog).where(AuditLog.action == "delivery.project.created"))
    assert row is not None and row.actor == "manager" and row.project_id == data["id"]
    assert row.actor_user_id == user_id(db, "manager")
    assert json.loads(row.detail_json)["slug"] == "alpha"


def test_create_requires_a_non_blank_idempotency_key(env):
    client, db, settings = env
    missing = client.post(PREFIX, json={"slug": "beta", "name": "Beta"}, headers=headers(settings, "admin"))
    envelope(missing, 400, code="IDEMPOTENCY_KEY_REQUIRED")
    blank = client.post(
        PREFIX, json={"slug": "beta", "name": "Beta"}, headers=headers(settings, "admin", key="   ")
    )
    envelope(blank, 400, code="IDEMPOTENCY_KEY_REQUIRED")
    too_long = client.post(
        PREFIX, json={"slug": "beta", "name": "Beta"}, headers=headers(settings, "admin", key="x" * 201)
    )
    envelope(too_long, 400, code="IDEMPOTENCY_KEY_INVALID")
    assert db.scalars(select(DeliveryProject)).all() == []


def test_replayed_create_has_one_effect_and_says_so(env):
    client, db, settings = env
    first, _ = make_project(client, settings, key="same-key")
    response = client.post(
        PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "manager", key="same-key")
    )
    body = envelope(response, 201)
    assert body["data"] == first
    assert response.headers["Idempotency-Replayed"] == "true"
    assert response.headers["ETag"] == f'"{first["version"]}"'
    assert len(db.scalars(select(DeliveryProject)).all()) == 1
    assert len(db.scalars(select(AuditLog)).all()) == 1


def test_same_key_with_a_different_body_is_rejected(env):
    client, db, settings = env
    make_project(client, settings, key="same-key")
    response = client.post(
        PREFIX, json={"slug": "other", "name": "Other"}, headers=headers(settings, "manager", key="same-key")
    )
    envelope(response, 409, code="IDEMPOTENCY_KEY_REUSED")
    assert len(db.scalars(select(DeliveryProject)).all()) == 1


def test_idempotency_keys_are_scoped_per_account(env):
    client, db, settings = env
    make_project(client, settings, "manager", slug="alpha", key="shared")
    data, _ = make_project(client, settings, "admin", slug="beta", key="shared")
    assert data["slug"] == "beta"
    assert len(db.scalars(select(DeliveryProject)).all()) == 2


def test_duplicate_slug_from_a_different_key_is_slug_taken(env):
    client, _, settings = env
    make_project(client, settings, key="k1")
    response = client.post(
        PREFIX, json={"slug": "alpha", "name": "Again"}, headers=headers(settings, "admin", key="k2")
    )
    envelope(response, 409, code="SLUG_TAKEN")


def test_unknown_body_field_and_bad_slug_are_422(env):
    client, _, settings = env
    extra = client.post(
        PREFIX,
        json={"slug": "alpha", "name": "Alpha", "version": 9},
        headers=headers(settings, "admin", key="k1"),
    )
    envelope(extra, 422, code="VALIDATION_ERROR")
    bad = client.post(
        PREFIX, json={"slug": "Not A Slug", "name": "Alpha"}, headers=headers(settings, "admin", key="k2")
    )
    envelope(bad, 422, code="VALIDATION_ERROR")


# --------------------------------------------------------------------------- #
# Reads and object authority (§4.2, §5.2)
# --------------------------------------------------------------------------- #


def test_reads_are_scoped_by_object_authority(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "manager")
    project_id = project["id"]

    admin_detail = client.get(f"{PREFIX}/{project_id}", headers=headers(settings, "admin"))
    assert envelope(admin_detail, 200)["data"]["my_authority"] == "admin"
    assert admin_detail.headers["ETag"] == '"1"'

    owner = client.get(f"{PREFIX}/{project_id}", headers=headers(settings, "manager"))
    detail = envelope(owner, 200)["data"]
    assert detail["my_authority"] == "manager"
    assert detail["counts"] == {"milestones": 0, "tasks": 0, "committed_tasks": 0, "members": 1}
    assert detail["repo_link"] is None

    # A Project Manager with no membership cannot tell the project exists.
    envelope(client.get(f"{PREFIX}/{project_id}", headers=headers(settings, "manager2")), 404)
    envelope(client.get(f"{PREFIX}/{project_id}/members", headers=headers(settings, "manager2")), 404)
    envelope(client.get(f"{PREFIX}/{project_id}/milestones", headers=headers(settings, "viewer")), 404)
    # W5 §6 adds the required collection capability, which the empty-list early return
    # builds too: this caller is the one who most needs to be told they may create a
    # project (see test_w5_allowed_actions.py).
    assert envelope(client.get(PREFIX, headers=headers(settings, "manager2")), 200)["data"] == {
        "items": [],
        "total": 0,
        "allowed_actions": {
            "project.create": {"authorized": True, "eligible": None, "reason": None}
        },
    }
    listed = envelope(client.get(PREFIX, headers=headers(settings, "admin")), 200)["data"]
    assert listed["total"] == 1 and listed["items"][0]["slug"] == "alpha"
    assert db  # fixture session kept alive for the assertions above


def test_member_authority_comes_from_the_assignment_not_the_account_tier(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    project_id = project["id"]
    # A `manager` account added as an ordinary member has member authority only.
    client.post(
        f"{PREFIX}/{project_id}/members",
        json={"user_id": user_id(db, "manager2"), "kind": "member"},
        headers=headers(settings, "admin", key="m1"),
    )
    detail = envelope(client.get(f"{PREFIX}/{project_id}", headers=headers(settings, "manager2")), 200)
    assert detail["data"]["my_authority"] == "member"
    # ... and may not touch the project, membership or milestones.
    envelope(
        client.patch(
            f"{PREFIX}/{project_id}", json={"name": "No"}, headers=headers(settings, "manager2", if_match=1)
        ),
        404,
    )
    envelope(
        client.post(
            f"{PREFIX}/{project_id}/milestones",
            json={"title": "No"},
            headers=headers(settings, "manager2", key="ms1"),
        ),
        404,
    )


def test_a_stale_manager_row_on_a_viewer_account_grants_only_member_authority(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    project_id = project["id"]
    # Hand-write the row the write-time check refuses, then prove authorization ignores it.
    db.add(
        DeliveryProjectMember(
            project_id=project_id, user_id=user_id(db, "viewer"), kind="manager", version=1
        )
    )
    db.commit()
    detail = envelope(client.get(f"{PREFIX}/{project_id}", headers=headers(settings, "viewer")), 200)
    assert detail["data"]["my_authority"] == "member"
    envelope(
        client.patch(
            f"{PREFIX}/{project_id}", json={"name": "No"}, headers=headers(settings, "viewer", if_match=1)
        ),
        404,
    )


# --------------------------------------------------------------------------- #
# If-Match / ETag protocol (§5.1)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("if_match", "status", "code"),
    [
        (None, 428, "IF_MATCH_REQUIRED"),
        ('"*"', 400, "IF_MATCH_INVALID"),
        ("*", 400, "IF_MATCH_INVALID"),
        ('W/"1"', 400, "IF_MATCH_INVALID"),
        ('"1", "2"', 400, "IF_MATCH_INVALID"),
        ('"99"', 412, "VERSION_CONFLICT"),
    ],
)
def test_update_if_match_contract(env, if_match, status, code):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    sent = headers(settings, "admin")
    if if_match is not None:
        sent["If-Match"] = if_match
    response = client.patch(f"{PREFIX}/{project['id']}", json={"name": "Renamed"}, headers=sent)
    body = envelope(response, status, code=code)
    if status == 412:
        assert body["error"]["details"] == {"current_version": 1}
    # No refusal may leave the project's write-lock bump behind.
    db.expire_all()
    row = db.get(DeliveryProject, project["id"])
    assert row.name == "Alpha" and row.version == 1 and row.write_seq == 0


def test_successful_update_bumps_version_and_returns_the_new_etag(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    response = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed", "description": "Now described"},
        headers=headers(settings, "admin", if_match=1),
    )
    data = envelope(response, 200)["data"]
    assert data["version"] == 2 and data["name"] == "Renamed"
    assert response.headers["ETag"] == '"2"'
    # The same If-Match cannot be replayed without a key.
    again = client.patch(
        f"{PREFIX}/{project['id']}", json={"name": "Third"}, headers=headers(settings, "admin", if_match=1)
    )
    assert envelope(again, 412, code="VERSION_CONFLICT")["error"]["details"] == {"current_version": 2}
    db.expire_all()
    assert db.get(DeliveryProject, project["id"]).write_seq == 1


def test_idempotency_key_on_an_update_wins_over_a_stale_if_match(env):
    client, _, settings = env
    project, _ = make_project(client, settings, "admin")
    first = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed"},
        headers=headers(settings, "admin", key="patch-1", if_match=1),
    )
    assert envelope(first, 200)["data"]["version"] == 2
    # The retry legitimately still holds version 1; replay beats 412 (§3.2).
    retry = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed"},
        headers=headers(settings, "admin", key="patch-1", if_match=1),
    )
    assert envelope(retry, 200)["data"]["version"] == 2
    assert retry.headers["Idempotency-Replayed"] == "true"


def test_archive_transition_and_the_unchanged_status_no_op(env):
    """Owner decision (stage 1 review): re-asserting the current status is a no-op for
    that field, so a client can send its whole form back as `{name, status}`."""
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    archived = client.patch(
        f"{PREFIX}/{project['id']}", json={"status": "archived"}, headers=headers(settings, "admin", if_match=1)
    )
    data = envelope(archived, 200)["data"]
    assert data["status"] == "archived" and data["archived_at"] is not None
    archived_at = data["archived_at"]

    # The same status again succeeds and leaves `archived_at` exactly where it was —
    # the timestamp must not be re-stamped by a repeat.
    repeat = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed", "status": "archived"},
        headers=headers(settings, "admin", if_match=2),
    )
    repeated = envelope(repeat, 200)["data"]
    assert repeated["name"] == "Renamed" and repeated["status"] == "archived"
    assert repeated["archived_at"] == archived_at
    assert repeated["version"] == 3

    restored = client.patch(
        f"{PREFIX}/{project['id']}", json={"status": "active"}, headers=headers(settings, "admin", if_match=3)
    )
    assert envelope(restored, 200)["data"]["archived_at"] is None
    # And re-asserting `active` on an active project is a no-op too.
    again = client.patch(
        f"{PREFIX}/{project['id']}", json={"status": "active"}, headers=headers(settings, "admin", if_match=4)
    )
    assert envelope(again, 200)["data"]["status"] == "active"


# --------------------------------------------------------------------------- #
# Members (§3.5, §5.3)
# --------------------------------------------------------------------------- #


def test_member_lifecycle_and_eligibility(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    pid = project["id"]
    viewer_id = user_id(db, "viewer")

    added = client.post(
        f"{PREFIX}/{pid}/members",
        json={"user_id": viewer_id, "kind": "member"},
        headers=headers(settings, "admin", key="m1"),
    )
    member = envelope(added, 201)["data"]
    assert member["account_role"] == "viewer" and member["kind"] == "member"
    assert added.headers["ETag"] == '"1"'

    # A `viewer` account may not hold project-manager membership (write-time half).
    not_eligible = client.patch(
        f"{PREFIX}/{pid}/members/{member['id']}",
        json={"kind": "manager"},
        headers=headers(settings, "admin", if_match=1),
    )
    envelope(not_eligible, 422, code="MEMBER_ROLE_NOT_ELIGIBLE")

    duplicate = client.post(
        f"{PREFIX}/{pid}/members",
        json={"user_id": viewer_id, "kind": "member"},
        headers=headers(settings, "admin", key="m2"),
    )
    envelope(duplicate, 409, code="ALREADY_MEMBER")

    removed = client.delete(
        f"{PREFIX}/{pid}/members/{member['id']}", headers=headers(settings, "admin", if_match=1)
    )
    assert envelope(removed, 200)["data"] == {"deleted": True}
    db.expire_all()
    assert db.get(DeliveryProjectMember, member["id"]) is None
    actions = db.scalars(select(AuditLog.action)).all()
    assert "delivery.member.added" in actions and "delivery.member.removed" in actions


def test_unknown_or_inactive_target_user_is_a_generic_404(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    pid = project["id"]
    envelope(
        client.post(
            f"{PREFIX}/{pid}/members",
            json={"user_id": 999_999},
            headers=headers(settings, "admin", key="m1"),
        ),
        404,
    )
    envelope(
        client.post(
            f"{PREFIX}/{pid}/members",
            json={"user_id": user_id(db, "inactive")},
            headers=headers(settings, "admin", key="m2"),
        ),
        404,
    )


def test_last_manager_cannot_be_demoted_or_removed(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "manager")
    pid = project["id"]
    own = db.scalar(
        select(DeliveryProjectMember).where(
            DeliveryProjectMember.project_id == pid, DeliveryProjectMember.kind == "manager"
        )
    )
    envelope(
        client.patch(
            f"{PREFIX}/{pid}/members/{own.id}",
            json={"kind": "member"},
            headers=headers(settings, "manager", if_match=1),
        ),
        409,
        code="LAST_MANAGER",
    )
    envelope(
        client.delete(f"{PREFIX}/{pid}/members/{own.id}", headers=headers(settings, "manager", if_match=1)),
        409,
        code="LAST_MANAGER",
    )
    # With a second manager in place, the demotion is allowed.
    client.post(
        f"{PREFIX}/{pid}/members",
        json={"user_id": user_id(db, "manager2"), "kind": "manager"},
        headers=headers(settings, "manager", key="m2"),
    )
    demoted = client.patch(
        f"{PREFIX}/{pid}/members/{own.id}",
        json={"kind": "member"},
        headers=headers(settings, "manager", if_match=1),
    )
    assert envelope(demoted, 200)["data"]["kind"] == "member"


def test_a_members_row_from_another_project_is_a_generic_404(env):
    client, db, settings = env
    first, _ = make_project(client, settings, "admin", slug="alpha", key="k1")
    second, _ = make_project(client, settings, "admin", slug="beta", key="k2")
    foreign = db.scalar(
        select(DeliveryProjectMember.id).where(DeliveryProjectMember.project_id == second["id"])
    )
    envelope(
        client.patch(
            f"{PREFIX}/{first['id']}/members/{foreign}",
            json={"kind": "member"},
            headers=headers(settings, "admin", if_match=1),
        ),
        404,
    )


# --------------------------------------------------------------------------- #
# Milestones (§5.3)
# --------------------------------------------------------------------------- #


def test_milestone_lifecycle(env):
    client, db, settings = env
    project, _ = make_project(client, settings, "manager")
    pid = project["id"]
    created = client.post(
        f"{PREFIX}/{pid}/milestones",
        json={"title": "Cutover", "due_date": "2027-01-15", "sort_order": 2},
        headers=headers(settings, "manager", key="ms1"),
    )
    milestone = envelope(created, 201)["data"]
    assert milestone["status"] == "open" and milestone["due_date"] == "2027-01-15"
    assert created.headers["ETag"] == '"1"'

    duplicate = client.post(
        f"{PREFIX}/{pid}/milestones",
        json={"title": "Cutover"},
        headers=headers(settings, "manager", key="ms2"),
    )
    envelope(duplicate, 409, code="MILESTONE_TITLE_TAKEN")

    patched = client.patch(
        f"{PREFIX}/{pid}/milestones/{milestone['id']}",
        json={"status": "closed", "due_date": None},
        headers=headers(settings, "manager", if_match=1),
    )
    updated = envelope(patched, 200)["data"]
    assert updated["status"] == "closed" and updated["due_date"] is None and updated["version"] == 2

    listed = envelope(client.get(f"{PREFIX}/{pid}/milestones", headers=headers(settings, "manager")), 200)
    assert listed["data"]["total"] == 1

    deleted = client.delete(
        f"{PREFIX}/{pid}/milestones/{milestone['id']}", headers=headers(settings, "manager", if_match=2)
    )
    assert envelope(deleted, 200)["data"] == {"deleted": True}
    db.expire_all()
    assert db.get(DeliveryMilestone, milestone["id"]) is None


def test_a_milestone_from_another_project_is_a_generic_404(env):
    client, _, settings = env
    first, _ = make_project(client, settings, "admin", slug="alpha", key="k1")
    second, _ = make_project(client, settings, "admin", slug="beta", key="k2")
    created = client.post(
        f"{PREFIX}/{second['id']}/milestones",
        json={"title": "Elsewhere"},
        headers=headers(settings, "admin", key="ms1"),
    )
    foreign = envelope(created, 201)["data"]["id"]
    envelope(
        client.patch(
            f"{PREFIX}/{first['id']}/milestones/{foreign}",
            json={"title": "Moved"},
            headers=headers(settings, "admin", if_match=1),
        ),
        404,
    )


def test_writes_to_a_missing_project_are_a_generic_404(env):
    client, _, settings = env
    envelope(
        client.post(
            f"{PREFIX}/999999/milestones",
            json={"title": "Nowhere"},
            headers=headers(settings, "admin", key="ms1"),
        ),
        404,
    )


# --------------------------------------------------------------------------- #
# The write transaction itself (§3.0–§3.0.2, §3.6)
# --------------------------------------------------------------------------- #


def test_the_project_write_lock_is_the_first_statement_and_preserves_updated_at(env, monkeypatch):
    """The lock bumps `write_seq` and nothing else a client can see, and the authority
    that *decides* the write is resolved after it — a pre-lock read must never decide.

    A keyed request now resolves authority once before the lock as well: that read is
    the replay gate (a stored receipt must not be handed to an actor who has since lost
    access), and `_attempt_write` rolls back before taking the lock, so the snapshot it
    saw cannot survive into the decision. The order is therefore replay gate → lock →
    the authority resolution that counts.
    """
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    db.expire_all()
    before = db.get(DeliveryProject, project["id"])
    stamp, seq = before.updated_at, before.write_seq

    order: list[str] = []
    real_lock = concurrency.lock_project

    def tracking_lock(session, project_id, *, missing_ok=False):
        order.append("lock")
        return real_lock(session, project_id, missing_ok=missing_ok)

    real_perform_marker = concurrency.project_authority

    def tracking_authority(session, user, proj):
        order.append("authority")
        return real_perform_marker(session, user, proj)

    monkeypatch.setattr(concurrency, "lock_project", tracking_lock)
    monkeypatch.setattr(concurrency, "project_authority", tracking_authority)
    response = client.post(
        f"{PREFIX}/{project['id']}/milestones",
        json={"title": "Locked"},
        headers=headers(settings, "admin", key="ms1"),
    )
    envelope(response, 201)
    # Replay gate, lock, the decision, then the post-lock replay gate. Round 3 moved
    # *every* receipt return behind one authorizing function, so the post-lock lookup
    # re-resolves authority too — one extra read on keyed writes, in exchange for an
    # exit that cannot be added without authorization. What matters is unchanged: the
    # lock comes before any authority resolution that can decide the write.
    assert order == ["authority", "lock", "authority", "authority"], order
    assert order.index("lock") == 1, order
    assert order[order.index("lock") + 1 :] == ["authority", "authority"], order
    db.expire_all()
    after = db.get(DeliveryProject, project["id"])
    assert after.write_seq == seq + 1
    assert after.updated_at == stamp  # a milestone create must not look like a project edit
    assert after.version == project["version"]


def test_authorization_is_re_evaluated_after_the_locks(env, monkeypatch):
    """A demotion that lands between the first authority resolution and the lock must
    decide the request: the decision that counts is the one made holding the lock."""
    client, db, settings = env
    project, _ = make_project(client, settings, "manager")
    real_lock = concurrency.lock_project

    def demote_then_lock(session, project_id):
        result = real_lock(session, project_id)
        session.execute(
            DeliveryProjectMember.__table__.delete().where(
                DeliveryProjectMember.project_id == project_id
            )
        )
        return result

    monkeypatch.setattr(concurrency, "lock_project", demote_then_lock)
    response = client.post(
        f"{PREFIX}/{project['id']}/milestones",
        json={"title": "Too late"},
        headers=headers(settings, "manager", key="ms1"),
    )
    envelope(response, 404)
    db.expire_all()
    assert db.scalars(select(DeliveryMilestone)).all() == []


def test_lock_contention_retries_and_then_answers_503_with_retry_after(env, monkeypatch):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    attempts: list[int] = []
    real_lock = concurrency.lock_project

    def busy(session, project_id):
        attempts.append(project_id)
        raise OperationalError("UPDATE delivery_projects", {}, Exception("database is locked"))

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
    # The create's own receipt survives; the contended write wrote none of its own.
    assert db.scalars(select(IdempotencyRecord.key)).all() == ["k-create"]

    # Contention that clears on a later attempt is not an error at all.
    calls = {"n": 0}

    def busy_once(session, project_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("UPDATE delivery_projects", {}, Exception("database is locked"))
        return real_lock(session, project_id)

    monkeypatch.setattr(concurrency, "lock_project", busy_once)
    retried = client.post(
        f"{PREFIX}/{project['id']}/milestones",
        json={"title": "Busy"},
        headers=headers(settings, "admin", key="ms2"),
    )
    envelope(retried, 201)
    assert calls["n"] == 2


def test_a_mid_handler_failure_leaves_no_effect_and_no_receipt(env, monkeypatch):
    client, db, settings = env
    project, _ = make_project(client, settings, "admin")
    before_audits = len(db.scalars(select(AuditLog)).all())

    def explode(*_args, **_kwargs):
        raise RuntimeError("synthetic mid-handler failure")

    # `routes` imported the helper by name, so the route's own reference is the one
    # that has to be replaced — patching the defining module would not be seen.
    monkeypatch.setattr(delivery_routes, "audit", explode)
    response = client.post(
        f"{PREFIX}/{project['id']}/milestones",
        json={"title": "Doomed"},
        headers=headers(settings, "admin", key="ms1"),
    )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    db.rollback()
    db.expire_all()
    assert db.scalars(select(DeliveryMilestone)).all() == []
    assert len(db.scalars(select(AuditLog)).all()) == before_audits
    assert db.scalars(select(IdempotencyRecord.key)).all() == ["k-create"]


def test_the_stored_receipt_is_the_exact_body_that_was_returned(env):
    client, db, settings = env
    data, response = make_project(client, settings, "admin", key="receipt")
    record = db.scalar(select(IdempotencyRecord))
    assert record is not None
    assert record.response_status == 201
    assert record.route == PREFIX
    assert record.method == "POST"
    assert json.loads(record.response_body_json) == response.json()
    assert len(record.request_hash) == 64

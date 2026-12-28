"""One regression test per finding in the W4 delivery review (review1).

Each test names the finding it pins. They live together so the next reviewer can see
at a glance that every reported hole has a test standing in it, rather than hunting
through nine suites.
"""

import json

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from backend.app.models import (
    DeliveryMilestone,
    DeliveryProject,
    DeliveryProjectMember,
    DeliveryRepoLink,
    IdempotencyRecord,
    User,
)
from backend.app.platform.delivery import concurrency
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    data_of,
    env as env,
    envelope,
    file_env as file_env,
    headers,
    make_project,
    make_task,
    user_id,
)

USERS = "/api/v1/users"


# --------------------------------------------------------------------------- #
# Important 1 — replay bypassed current authorization.
# --------------------------------------------------------------------------- #


def test_a_replay_is_refused_once_the_actor_loses_membership(env):
    """A receipt is a response: an actor who can no longer see the project must not
    get one back, 201 and `Idempotency-Replayed` included."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="m1")

    created = client.post(
        f"{PREFIX}/{pid}/milestones",
        json={"title": "Cutover"},
        headers=headers(settings, "manager", key="ms1"),
    )
    data_of(created, 201)
    # The same request replays while the membership stands...
    replayed = client.post(
        f"{PREFIX}/{pid}/milestones",
        json={"title": "Cutover"},
        headers=headers(settings, "manager", key="ms1"),
    )
    assert replayed.status_code == 201 and replayed.headers["Idempotency-Replayed"] == "true"

    db.execute(
        DeliveryProjectMember.__table__.delete().where(
            DeliveryProjectMember.project_id == pid,
            DeliveryProjectMember.user_id == user_id(db, "manager"),
        )
    )
    db.commit()

    after = client.post(
        f"{PREFIX}/{pid}/milestones",
        json={"title": "Cutover"},
        headers=headers(settings, "manager", key="ms1"),
    )
    envelope(after, 404)
    assert "Idempotency-Replayed" not in after.headers


def test_a_replay_is_refused_once_the_actor_is_demoted_or_deactivated(env):
    client, db, settings = env
    project = make_project(client, settings, "manager")
    pid = project["id"]
    data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones",
            json={"title": "Cutover"},
            headers=headers(settings, "manager", key="ms1"),
        ),
        201,
    )
    # Demoted to an account with no `projects:write`: the replay is the area's 404.
    db.execute(User.__table__.update().where(User.username == "manager").values(role="viewer"))
    db.commit()
    envelope(
        client.post(
            f"{PREFIX}/{pid}/milestones",
            json={"title": "Cutover"},
            headers=headers(settings, "manager", key="ms1"),
        ),
        404,
    )
    # Restored but deactivated: the legacy auth dependency answers 403 "Account is
    # disabled" before any delivery code runs, so the receipt is still not returned.
    # The *mid-request* deactivation — the one delivery itself has to catch — is
    # `test_a_deactivation_between_the_area_gate_and_the_lock_refuses_the_create`.
    db.execute(
        User.__table__.update().where(User.username == "manager").values(role="manager", active=False)
    )
    db.commit()
    disabled = client.post(
        f"{PREFIX}/{pid}/milestones",
        json={"title": "Cutover"},
        headers=headers(settings, "manager", key="ms1"),
    )
    assert disabled.status_code == 403, disabled.text
    assert "Idempotency-Replayed" not in disabled.headers


def test_a_replay_does_not_re_run_version_or_state_preconditions(env):
    """The decided behaviour: authorize a replay, but never re-check its preconditions.
    A retried PATCH legitimately holds the pre-write version."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    first = data_of(
        client.patch(
            f"{PREFIX}/{project['id']}",
            json={"name": "Renamed"},
            headers=headers(settings, "admin", key="p1", if_match=1),
        ),
        200,
    )
    assert first["version"] == 2
    again = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed"},
        headers=headers(settings, "admin", key="p1", if_match=1),
    )
    assert again.status_code == 200 and again.headers["Idempotency-Replayed"] == "true"
    assert again.json()["data"] == first


# --------------------------------------------------------------------------- #
# Important 2 — project creation skipped the post-lock role check.
# --------------------------------------------------------------------------- #


def test_a_demotion_between_the_area_gate_and_the_lock_refuses_the_create(env, monkeypatch):
    client, db, settings = env
    real_lock = concurrency.lock_users

    def demote_then_lock(session, user_ids, *, mode="share"):
        result = real_lock(session, user_ids, mode=mode)
        session.execute(User.__table__.update().where(User.username == "manager").values(role="viewer"))
        return result

    monkeypatch.setattr(concurrency, "lock_users", demote_then_lock)
    response = client.post(
        PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "manager", key="c1")
    )
    envelope(response, 404)
    db.rollback()
    db.expire_all()
    assert db.scalars(select(DeliveryProject)).all() == []


def test_a_deactivation_between_the_area_gate_and_the_lock_refuses_the_create(env, monkeypatch):
    client, db, settings = env
    real_lock = concurrency.lock_users

    def deactivate_then_lock(session, user_ids, *, mode="share"):
        result = real_lock(session, user_ids, mode=mode)
        session.execute(User.__table__.update().where(User.username == "manager").values(active=False))
        return result

    monkeypatch.setattr(concurrency, "lock_users", deactivate_then_lock)
    envelope(
        client.post(
            PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "manager", key="c1")
        ),
        404,
    )
    db.rollback()


def test_project_creation_authority_is_not_manager_for_every_non_admin(env):
    """The old default handed `manager` authority to anybody who was not an admin."""
    client, db, settings = env
    # A `viewer` is refused by the area, before and after the locks.
    envelope(
        client.post(
            PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers=headers(settings, "viewer", key="c1")
        ),
        404,
    )
    assert db.scalars(select(DeliveryProject)).all() == []


# --------------------------------------------------------------------------- #
# Important 3 — real psycopg 3 contention errors were not retried.
# --------------------------------------------------------------------------- #


def test_sqlstate_is_read_under_both_driver_attribute_names():
    class Psycopg3Error(Exception):
        sqlstate = "40P01"

    class Psycopg2Error(Exception):
        pgcode = "40001"

    for orig in (Psycopg3Error("deadlock detected"), Psycopg2Error("could not serialize")):
        exc = OperationalError("UPDATE delivery_projects", {}, orig)
        assert concurrency.is_write_contention(exc) is True, type(orig).__name__
        assert concurrency.sqlstate_of(exc) in ("40P01", "40001")


def test_real_psycopg_error_classes_are_recognised_as_contention():
    """Built against the installed driver's own classes, not a stand-in."""
    psycopg = pytest.importorskip("psycopg")
    for error_class, sqlstate in (
        (psycopg.errors.DeadlockDetected, "40P01"),
        (psycopg.errors.SerializationFailure, "40001"),
    ):
        orig = error_class("synthetic")
        # psycopg 3 derives `sqlstate` from the class itself.
        assert orig.sqlstate == sqlstate, (error_class.__name__, orig.sqlstate)
        exc = OperationalError("UPDATE delivery_projects", {}, orig)
        assert concurrency.is_write_contention(exc) is True, error_class.__name__


def test_a_psycopg_deadlock_retries_and_then_answers_503(env, monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    client, db, settings = env
    project = make_project(client, settings, "admin")
    attempts = []

    def deadlock(session, project_id, *, missing_ok=False):
        attempts.append(project_id)
        raise OperationalError("UPDATE delivery_projects", {}, psycopg.errors.DeadlockDetected("synthetic"))

    monkeypatch.setattr(concurrency, "lock_project", deadlock)
    response = client.post(
        f"{PREFIX}/{project['id']}/milestones",
        json={"title": "Busy"},
        headers=headers(settings, "admin", key="ms1"),
    )
    envelope(response, 503, code="WRITE_CONFLICT_RETRY")
    assert response.headers["Retry-After"] == "1"
    assert len(attempts) == concurrency.MAX_WRITE_ATTEMPTS


# --------------------------------------------------------------------------- #
# Important 4 — delete_user lock order and contention retries.
# --------------------------------------------------------------------------- #


def test_delete_user_takes_the_user_lock_as_its_first_statement(env):
    """Nothing — not the membership enumeration, not the admin row — may be read
    before the lock: on SQLite that would make the lock an upgrade, not a queue."""
    from sqlalchemy import event

    client, db, settings = env
    project = make_project(client, settings, "admin")
    add_member(client, settings, project["id"], user_id(db, "viewer"), key="m1")
    target = user_id(db, "viewer")

    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.split()))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert client.delete(f"{USERS}/{target}", headers=headers(settings, "admin")).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", record)

    lock_at = next(
        (
            index
            for index, statement in enumerate(statements)
            if statement.startswith("UPDATE users SET updated_at")
            or ("FROM users" in statement and "FOR UPDATE" in statement)
        ),
        -1,
    )
    assert lock_at >= 0, statements
    membership_at = next(
        (
            index
            for index, statement in enumerate(statements)
            if "delivery_project_members" in statement
        ),
        -1,
    )
    assert membership_at > lock_at, [statements[lock_at], statements[max(membership_at, 0)]]


def test_delete_user_retries_contention_and_then_answers_503(env, monkeypatch):
    client, db, settings = env
    target = user_id(db, "viewer")
    attempts = []

    def busy(session, user_ids, *, mode="share"):
        attempts.append(tuple(sorted(user_ids)))
        raise OperationalError("UPDATE users", {}, Exception("database is locked"))

    monkeypatch.setattr("backend.app.routes.lock_users", busy)
    response = client.delete(f"{USERS}/{target}", headers=headers(settings, "admin"))
    envelope(response, 503, code="WRITE_CONFLICT_RETRY")
    assert response.headers["Retry-After"] == "1"
    assert len(attempts) == 3
    db.rollback()
    db.expire_all()
    assert db.get(User, target) is not None


def test_delete_user_locks_both_rows_in_ascending_id(env, monkeypatch):
    client, db, settings = env
    target = user_id(db, "viewer")
    admin_id = user_id(db, "admin")
    seen: list[tuple[list[int], str]] = []
    real_lock = concurrency.lock_users

    def record(session, user_ids, *, mode="share"):
        seen.append((sorted(int(value) for value in user_ids), mode))
        return real_lock(session, user_ids, mode=mode)

    monkeypatch.setattr("backend.app.routes.lock_users", record)
    assert client.delete(f"{USERS}/{target}", headers=headers(settings, "admin")).status_code == 200

    # Both rows are still locked, still in ascending `id`, and the row being removed is
    # still taken exclusively. What W5 changed is that they are one locking statement
    # each rather than one `IN` list, because the acting admin's row now takes
    # `FOR SHARE` — the mode that does *not* conflict with the `FOR KEY SHARE` a
    # concurrent delivery write takes on `users` through
    # `delivery_projects.created_by_user_id`, which is the PG17 deadlock cycle.
    locked = [ids for ids, _ in seen]
    assert [uid for ids in locked for uid in ids] == sorted([admin_id, target])
    assert all(ids == sorted(ids) for ids in locked)
    modes = {uid: mode for ids, mode in seen for uid in ids}
    assert modes[target] == "update", "delete_user takes the row it is about to remove FOR UPDATE"
    assert modes[admin_id] == "share", "the acting admin's row must not be exclusive"


# --------------------------------------------------------------------------- #
# Important 5 — the fingerprint lost field presence.
# --------------------------------------------------------------------------- #


def test_an_added_explicit_null_is_a_changed_body_not_a_replay(env):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "viewer"), key="m1")
    viewer = user_id(db, "viewer")
    task = make_task(client, settings, pid, assignee=viewer, key="t1")

    first = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"description": "Notes"},
            headers=headers(settings, "admin", key="tp1", if_match=task["version"]),
        ),
        200,
    )
    assert first["assignee_user_id"] == viewer

    # Same key, a body that *also* clears the assignee: a different request.
    response = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "Notes", "assignee_user_id": None},
        headers=headers(settings, "admin", key="tp1", if_match=task["version"]),
    )
    envelope(response, 409, code="IDEMPOTENCY_KEY_REUSED")
    db.expire_all()
    from backend.app.models import DeliveryTask

    assert db.get(DeliveryTask, task["id"]).assignee_user_id == viewer


def test_omitted_and_explicitly_null_fields_hash_differently():
    from backend.app.platform.delivery.schemas import TaskPatch

    omitted = TaskPatch.model_validate({"description": "x"})
    explicit = TaskPatch.model_validate({"description": "x", "milestone_id": None})
    assert concurrency._canonical_body(omitted) == {"description": "x"}
    assert concurrency._canonical_body(explicit) == {"description": "x", "milestone_id": None}


# --------------------------------------------------------------------------- #
# Important 6 — delivery write contracts omitted response shapes.
# --------------------------------------------------------------------------- #


def test_no_delivery_write_has_an_empty_success_schema():
    from backend.app.main import create_app

    document = create_app().openapi()
    empty = []
    for path, operations in document["paths"].items():
        if "/platform/projects" not in path:
            continue
        for method, operation in operations.items():
            if method.upper() not in ("POST", "PATCH", "DELETE"):
                continue
            for code, response in operation.get("responses", {}).items():
                if not code.startswith("2"):
                    continue
                schema = response.get("content", {}).get("application/json", {}).get("schema")
                if not schema:
                    empty.append((method.upper(), path, code))
    assert empty == [], empty


# --------------------------------------------------------------------------- #
# Important 8 — a concurrent repo reservation must be 409, not 500.
# --------------------------------------------------------------------------- #


def test_every_delivery_unique_constraint_is_mapped_to_a_conflict():
    """The project lock serializes writes *within* a project, so a cross-project
    UNIQUE race has nothing but this mapping between it and a 500."""
    from backend.app import models

    declared = {
        constraint.name
        for table in models.Base.metadata.tables.values()
        if table.name.startswith("delivery_")
        for constraint in table.constraints
        if type(constraint).__name__ == "UniqueConstraint"
    }
    # `uq_delivery_milestone_id_project` exists only to anchor the composite FK on
    # `delivery_tasks`; no write can collide on it, since `id` is a fresh PK.
    structural = {"uq_delivery_milestone_id_project"}
    unmapped = sorted(declared - structural - set(concurrency.MAPPED_UNIQUE_CONSTRAINTS))
    assert unmapped == [], unmapped


def test_the_losing_insert_on_a_shared_repo_is_repo_already_linked(env, monkeypatch):
    """Both actors pass the pre-check; the loser must land on the mapped 409."""
    client, db, settings = env
    first = make_project(client, settings, "admin", slug="alpha", key="p1")
    second = make_project(client, settings, "admin", slug="beta", key="p2")
    data_of(
        client.post(
            f"{PREFIX}/{first['id']}/repo-link",
            json={"provider": "github", "provider_repo_id": "R_1"},
            headers=headers(settings, "admin", key="r1"),
        ),
        201,
    )

    # Neutralize the service-layer pre-check to stand exactly where the race lands:
    # two writers who both saw the repo as free.
    import backend.app.platform.delivery.tasks as delivery_tasks

    real_scalar = type(db).scalar

    def blind_scalar(self, statement, *args, **kwargs):
        text = str(statement)
        if "delivery_repo_links" in text and "provider_repo_id" in text:
            return None
        return real_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(type(db), "scalar", blind_scalar)
    response = client.post(
        f"{PREFIX}/{second['id']}/repo-link",
        json={"provider": "github", "provider_repo_id": "R_1"},
        headers=headers(settings, "admin", key="r2"),
    )
    monkeypatch.undo()
    envelope(response, 409, code="REPO_ALREADY_LINKED")
    db.rollback()
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(DeliveryRepoLink)) == 1
    assert delivery_tasks is not None


# --------------------------------------------------------------------------- #
# Minor 1 — explicit null on a NOT NULL column.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("target", "body"),
    [
        ("project", {"name": None}),
        ("project", {"description": None}),
        ("project", {"status": None}),
        ("milestone", {"title": None}),
        ("milestone", {"description": None}),
        ("task", {"description": None}),
        ("task", {"title": None}),
        ("task", {"weight": None}),
    ],
)
def test_an_explicit_null_on_a_non_nullable_field_is_422(env, target, body):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    if target == "project":
        path, version = f"{PREFIX}/{pid}", project["version"]
    elif target == "milestone":
        milestone = data_of(
            client.post(
                f"{PREFIX}/{pid}/milestones", json={"title": "M"}, headers=headers(settings, "admin", key="ms1")
            ),
            201,
        )
        path, version = f"{PREFIX}/{pid}/milestones/{milestone['id']}", milestone["version"]
    else:
        task = make_task(client, settings, pid, key="t1")
        path, version = f"{PREFIX}/{pid}/tasks/{task['id']}", task["version"]

    response = client.patch(path, json=body, headers=headers(settings, "admin", if_match=version))
    envelope(response, 422, code="VALIDATION_ERROR")


def test_a_genuinely_nullable_field_still_accepts_an_explicit_null(env):
    """`due_date`, `milestone_id` and `assignee_user_id` are nullable in the schema:
    clearing them is a real edit, not a malformed request."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "viewer"), key="m1")
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones",
            json={"title": "M", "due_date": "2027-02-01"},
            headers=headers(settings, "admin", key="ms1"),
        ),
        201,
    )
    cleared = data_of(
        client.patch(
            f"{PREFIX}/{pid}/milestones/{milestone['id']}",
            json={"due_date": None},
            headers=headers(settings, "admin", if_match=milestone["version"]),
        ),
        200,
    )
    assert cleared["due_date"] is None

    task = make_task(client, settings, pid, assignee=user_id(db, "viewer"), key="t1")
    unassigned = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"assignee_user_id": None, "milestone_id": None},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )
    assert unassigned["assignee_user_id"] is None and unassigned["milestone_id"] is None


# --------------------------------------------------------------------------- #
# Minor 2 — an unbounded If-Match integer reached a driver bind.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("raw", ["9" * 30, str(2**31), str(2**63)])
def test_an_unrepresentable_if_match_is_400_not_500(env, raw):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    response = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed"},
        headers=headers(settings, "admin", if_match=raw),
    )
    body = envelope(response, 400, code="IF_MATCH_INVALID")
    assert body["error"]["details"]["max_version"] == concurrency.MAX_VERSION
    db.expire_all()
    assert db.get(DeliveryProject, project["id"]).version == 1


def test_the_largest_representable_if_match_is_still_a_412(env):
    """The bound rejects what cannot exist; it must not swallow a legitimate stale one."""
    client, _, settings = env
    project = make_project(client, settings, "admin")
    response = client.patch(
        f"{PREFIX}/{project['id']}",
        json={"name": "Renamed"},
        headers=headers(settings, "admin", if_match=str(concurrency.MAX_VERSION)),
    )
    envelope(response, 412, code="VERSION_CONFLICT")


# --------------------------------------------------------------------------- #
# Minor 3 — FOR SHARE, not FOR NO KEY UPDATE.
# --------------------------------------------------------------------------- #


def test_the_delivery_users_lock_compiles_to_for_share():
    from sqlalchemy import select as sa_select
    from sqlalchemy.dialects import postgresql

    shared = sa_select(User.id).where(User.id.in_([1, 2])).order_by(User.id).with_for_update(read=True)
    sql = str(shared.compile(dialect=postgresql.dialect()))
    assert "FOR SHARE" in sql, sql
    assert "FOR NO KEY UPDATE" not in sql
    assert "FOR KEY SHARE" not in sql

    exclusive = sa_select(User.id).where(User.id.in_([1, 2])).order_by(User.id).with_for_update()
    assert "FOR UPDATE" in str(exclusive.compile(dialect=postgresql.dialect()))


def test_lock_users_emits_for_share_for_delivery_and_for_update_for_delete_user(file_env):
    """Checked against whichever engine the suite is running on."""
    from sqlalchemy import event

    client, factory, settings = file_env
    with factory() as db:
        if db.get_bind().dialect.name != "postgresql":
            pytest.skip("row locks only exist on PostgreSQL; SQLite takes the no-op write")
        statements: list[str] = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(" ".join(statement.split()))

        engine = db.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            concurrency.lock_users(db, [1, 2])
            concurrency.lock_users(db, [1, 2], mode="update")
        finally:
            event.remove(engine, "before_cursor_execute", record)
            db.rollback()

    assert any("FOR SHARE" in statement for statement in statements), statements
    assert any(
        "FOR UPDATE" in statement and "FOR NO KEY UPDATE" not in statement for statement in statements
    ), statements
    assert not any("FOR NO KEY UPDATE" in statement for statement in statements), statements


# --------------------------------------------------------------------------- #
# Important 7 — the generated client could not perform cookie writes.
# --------------------------------------------------------------------------- #


def test_the_generated_client_sends_the_csrf_header_on_unsafe_methods():
    from pathlib import Path

    from backend.app.platform.sessions import CSRF_COOKIE

    client_ts = (Path(__file__).resolve().parents[2] / "contracts" / "typescript" / "client.ts").read_text()
    assert "X-CSRF-Token" in client_ts
    # The cookie name must be the one the server actually sets.
    assert f'CSRF_COOKIE = "{CSRF_COOKIE}"' in client_ts
    assert "UNSAFE_METHODS" in client_ts
    for method in ("POST", "PATCH", "DELETE"):
        assert f'"{method}"' in client_ts


def test_the_backend_really_refuses_a_cookie_write_without_the_header(env):
    """What the client was failing to satisfy, asserted against the server."""
    from backend.tests.conftest import cookie_login

    client, db, settings = env
    csrf = cookie_login(client, "admin")
    without = client.post(
        PREFIX, json={"slug": "alpha", "name": "Alpha"}, headers={"Idempotency-Key": "c1"}
    )
    assert without.status_code == 403, without.text
    with_header = client.post(
        PREFIX,
        json={"slug": "alpha", "name": "Alpha"},
        headers={"Idempotency-Key": "c1", "X-CSRF-Token": csrf},
    )
    assert with_header.status_code == 201, with_header.text
    assert db.scalar(select(func.count()).select_from(DeliveryProject)) == 1


# --------------------------------------------------------------------------- #
# Nothing above may have cost the suite its existing guarantees.
# --------------------------------------------------------------------------- #


def test_a_normal_create_still_writes_exactly_one_receipt_and_one_project(env):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(DeliveryProject)) == 1
    receipts = db.scalars(select(IdempotencyRecord)).all()
    assert len(receipts) == 1
    assert json.loads(receipts[0].response_body_json)["data"]["id"] == project["id"]
    assert db.scalar(select(func.count()).select_from(DeliveryMilestone)) == 0

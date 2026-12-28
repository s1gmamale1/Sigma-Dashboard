"""One regression test per finding in the W4 delivery review, round 3.

Rounds 1 and 2 are pinned by their own files; this one pins round 3 plus the leaked
environment setting the supervisor reported alongside it.
"""

import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app.models import DeliveryTask, User
from backend.app import routes
from backend.app.platform.delivery import concurrency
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

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
sys.path.insert(0, str(CONTRACTS.parent))

USERS = "/api/v1/users"


@pytest.fixture
def assigned(env):
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "viewer"), key="mx1")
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


# --------------------------------------------------------------------------- #
# r3-1 — the IntegrityError rollback exit skipped route authorization.
# --------------------------------------------------------------------------- #


def test_the_integrity_error_rollback_replay_refuses_an_unassigned_actor(assigned, monkeypatch):
    """The r3-1 probe, reaching the exit it is about (r4-2 rewrote this test).

    The previous version unassigned the task during the *early* receipt lookup, so
    authorization refused the next attempt before any collision — the assertion passed
    through `HTTPException` and the `IntegrityError` branch was never entered. This
    version forces the collision first and only then changes assignment:

      1. both pre-conflict receipt lookups miss, as they do when the winner commits
         late, so the handler re-applies the effect;
      2. inserting the receipt collides on `uq_platform_idempotency_user_key` and the
         transaction rolls back — observed directly, not inferred;
      3. *after* that rollback the task is unassigned, so the rollback path's
         authorization is the thing that decides;
      4. the response is the generic 404 and carries no replay header.
    """
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    client, db, settings, pid, task = assigned
    first = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"description": "Mine"},
            headers=headers(settings, "viewer", key="tp1", if_match=task["version"]),
        ),
        200,
    )
    assert first["description"] == "Mine"

    integrity_errors: list[IntegrityError] = []
    real_commit = Session.commit

    def commit_watching_for_the_collision(self, *args, **kwargs):
        try:
            return real_commit(self, *args, **kwargs)
        except IntegrityError as exc:
            integrity_errors.append(exc)
            raise

    # Step 1: the early and post-lock lookups miss. Assignment is untouched here, so
    # the attempt runs all the way to the receipt insert.
    real_receipt = concurrency._read_receipt
    lookups = {"n": 0}

    def miss_before_the_collision(session, actor_id, key, fingerprint):
        lookups["n"] += 1
        if integrity_errors:
            return real_receipt(session, actor_id, key, fingerprint)
        return None

    # Step 3: the first authorization *after* the rollback sees an unassigned task.
    real_authorize = concurrency.authorize_attempt
    unassigned_after_rollback = {"done": False}

    def unassign_once_rolled_back(db_, actor_id, **kwargs):
        if integrity_errors and not unassigned_after_rollback["done"]:
            db_.execute(
                DeliveryTask.__table__.update()
                .where(DeliveryTask.id == task["id"])
                .values(assignee_user_id=None)
            )
            db_.commit()
            unassigned_after_rollback["done"] = True
        return real_authorize(db_, actor_id, **kwargs)

    monkeypatch.setattr(Session, "commit", commit_watching_for_the_collision)
    monkeypatch.setattr(concurrency, "_read_receipt", miss_before_the_collision)
    monkeypatch.setattr(concurrency, "authorize_attempt", unassign_once_rolled_back)
    # The retry carries the *current* version: a stale one is now answered with 412
    # before any effect (r4-1), which would stop short of the collision this test is
    # about. The fingerprint is over method, route, path params and body — not
    # `If-Match` — so the stored receipt still matches.
    response = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "Mine"},
        headers=headers(settings, "viewer", key="tp1", if_match=first["version"]),
    )
    monkeypatch.undo()

    # Step 2, asserted rather than assumed: the IntegrityError path really was taken.
    assert integrity_errors, "the receipt insert never collided — wrong path again"
    assert "uq_platform_idempotency_user_key" in str(
        getattr(integrity_errors[0], "orig", integrity_errors[0])
    ) or "platform_idempotency_keys" in str(getattr(integrity_errors[0], "orig", integrity_errors[0]))
    assert unassigned_after_rollback["done"], "assignment was never changed after the rollback"
    # Step 4.
    envelope(response, 404)
    assert "Idempotency-Replayed" not in response.headers


def test_the_integrity_error_rollback_replays_for_an_actor_who_is_still_authorized(assigned, monkeypatch):
    """The other half: reaching that exit with authorization intact *does* replay, so
    the test above is proving the authorization and not merely the collision."""
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    client, db, settings, pid, task = assigned
    first = data_of(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"description": "Mine"},
            headers=headers(settings, "viewer", key="tp1", if_match=task["version"]),
        ),
        200,
    )

    integrity_errors: list[IntegrityError] = []
    real_commit = Session.commit

    def commit_spy(self, *args, **kwargs):
        try:
            return real_commit(self, *args, **kwargs)
        except IntegrityError as exc:
            integrity_errors.append(exc)
            raise

    real_receipt = concurrency._read_receipt

    def miss_before_the_collision(session, actor_id, key, fingerprint):
        if integrity_errors:
            return real_receipt(session, actor_id, key, fingerprint)
        return None

    monkeypatch.setattr(Session, "commit", commit_spy)
    monkeypatch.setattr(concurrency, "_read_receipt", miss_before_the_collision)
    response = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "Mine"},
        headers=headers(settings, "viewer", key="tp1", if_match=first["version"]),
    )
    monkeypatch.undo()

    assert integrity_errors, "the receipt insert never collided — wrong path"
    assert response.status_code == 200, response.text
    assert response.headers["Idempotency-Replayed"] == "true"
    assert response.json()["data"] == first


def test_every_receipt_return_goes_through_the_one_authorized_function():
    """Structural, because this is the hole that reopened twice: `_read_receipt` must
    have exactly one caller, and that caller must authorize first."""
    import inspect

    source = inspect.getsource(concurrency)
    assert source.count("_read_receipt(") == 2, "one definition, one call site"
    replay_source = inspect.getsource(concurrency.authorized_replay)
    assert "authorize_attempt(" in replay_source
    assert replay_source.index("authorize_attempt(") < replay_source.index("_read_receipt(")
    # Every exit that can replay calls the single function.
    assert inspect.getsource(concurrency.run_write).count("authorized_replay(") == 3
    assert inspect.getsource(concurrency._attempt_write).count("authorized_replay(") == 1


def test_route_authorization_is_a_required_argument_everywhere():
    """No default means no write route can silently omit it."""
    import inspect

    for function in (concurrency.run_write, concurrency.authorize_attempt, concurrency.authorized_replay):
        parameter = inspect.signature(function).parameters["route_authorize"]
        assert parameter.default is inspect.Parameter.empty, function.__name__

    delivery = Path(__file__).resolve().parents[1] / "app" / "platform" / "delivery"
    for name in ("routes.py", "tasks.py"):
        text = (delivery / name).read_text()
        assert text.count("return run_write(") == text.count("route_authorize="), name


# --------------------------------------------------------------------------- #
# r3-2 — deleting the acting admin between retries raised ObjectDeletedError.
# --------------------------------------------------------------------------- #


def test_deleting_the_acting_admin_between_attempts_gives_the_controlled_401(env, monkeypatch):
    client, db, settings = env
    target = user_id(db, "viewer")
    admin_id = user_id(db, "admin2")
    # Counted at `_delete_user_locked`: an attempt is a transaction, and W5 takes the
    # actor's row and the target's row with one locking statement each (ascending id,
    # FOR SHARE then FOR UPDATE), so a lock-call count is no longer an attempt count.
    state = {"attempt": 0, "deleted": False}
    real_lock = concurrency.lock_users
    real_attempt = routes._delete_user_locked

    def counted(*args, **kwargs):
        state["attempt"] += 1
        return real_attempt(*args, **kwargs)

    def delete_actor_on_first_attempt(session, user_ids, *, mode="share"):
        result = real_lock(session, user_ids, mode=mode)
        if not state["deleted"]:
            from backend.app.platform.delivery.cleanup import MembershipSetChanged

            state["deleted"] = True
            session.execute(User.__table__.delete().where(User.id == admin_id))
            session.commit()
            raise MembershipSetChanged()
        return result

    monkeypatch.setattr(routes, "_delete_user_locked", counted)
    monkeypatch.setattr("backend.app.routes.lock_users", delete_actor_on_first_attempt)
    response = client.delete(f"{USERS}/{target}", headers=headers(settings, "admin2"))
    # The controlled refusal, not a 500 from an expired ORM instance.
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "HTTP_ERROR"
    assert state["attempt"] == 2
    db.rollback()
    db.expire_all()
    assert db.get(User, target) is not None


def test_the_audit_row_names_the_revalidated_actor(env):
    from backend.app.models import AuditLog

    client, db, settings = env
    target = user_id(db, "viewer")
    assert client.delete(f"{USERS}/{target}", headers=headers(settings, "admin")).status_code == 200
    db.expire_all()
    row = db.scalar(select(AuditLog).where(AuditLog.action == "delete_user"))
    assert row is not None and row.actor == "admin"


# --------------------------------------------------------------------------- #
# r3-3 — the published 422 excluded ordinary validation errors.
# --------------------------------------------------------------------------- #


def _resolve(schema: dict, document: dict) -> dict:
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return document["components"]["schemas"][name]
    return schema


def _matches(body: dict, schema: dict, document: dict) -> bool:
    """Enough of JSON Schema for these envelopes: `anyOf`, `$ref`, required, enum.

    `jsonschema` is not a dependency of this repo, and adding one for a contract test
    would be a heavier change than the check deserves.
    """
    schema = _resolve(schema, document)
    if "anyOf" in schema:
        return any(_matches(body, branch, document) for branch in schema["anyOf"])
    for name in schema.get("required", []):
        if name not in body:
            return False
    for name, definition in schema.get("properties", {}).items():
        if name not in body or body[name] is None:
            continue
        definition = _resolve(definition, document)
        if "anyOf" in definition:
            if not any(_matches(body[name], branch, document) for branch in definition["anyOf"]):
                return False
            continue
        if "enum" in definition and body[name] not in definition["enum"]:
            return False
        if "const" in definition and body[name] != definition["const"]:
            return False
        if definition.get("type") == "object" and isinstance(body[name], dict):
            if not _matches(body[name], definition, document):
                return False
    return True


@pytest.fixture(scope="module")
def document() -> dict:
    from backend.app.main import create_app

    return create_app().openapi()


def test_real_error_responses_validate_against_their_declared_schemas(assigned, document):
    """The review's point: declaring a schema proves nothing until a real body is
    checked against it."""
    client, db, settings, pid, task = assigned
    path_template = PREFIX + "/{project_id}/tasks/{task_id}"
    cases = [
        # Ordinary request validation — pydantic, code `VALIDATION_ERROR`.
        ({"description": None}, 422),
        ({"invented_field": 1}, 422),
        # A coded delivery refusal on the same route and the same status.
        ({"weight": 0}, 422),
    ]
    for body, status_code in cases:
        response = client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json=body,
            headers=headers(settings, "admin", if_match=task["version"]),
        )
        assert response.status_code == status_code, (body, response.text)
        declared = document["paths"][path_template]["patch"]["responses"][str(status_code)]
        schema = declared["content"]["application/json"]["schema"]
        assert _matches(response.json(), schema, document), (body, response.json())

    # And the coded statuses too, so the union is not only exercised at 422.
    stale = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "x"},
        headers=headers(settings, "admin", if_match=99),
    )
    assert stale.status_code == 412
    schema = document["paths"][path_template]["patch"]["responses"]["412"]["content"][
        "application/json"
    ]["schema"]
    assert _matches(stale.json(), schema, document), stale.json()


def test_the_422_schema_accepts_both_shapes(document):
    schema = document["paths"][PREFIX + "/{project_id}/tasks/{task_id}"]["patch"]["responses"]["422"][
        "content"
    ]["application/json"]["schema"]
    branches = {branch["$ref"].rsplit("/", 1)[-1] for branch in schema["anyOf"]}
    assert branches == {"ValidationErrorEnvelope", "DeliveryErrorEnvelope"}
    codes = document["components"]["schemas"]["ValidationErrorBody"]["properties"]["code"]
    # pydantic renders a single-value Literal as `const`, not a one-element `enum`.
    assert codes.get("const") == "VALIDATION_ERROR" or codes.get("enum") == ["VALIDATION_ERROR"]


# --------------------------------------------------------------------------- #
# r3-4 — a non-ASCII digit in If-Match reached `int()` and 500'd.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("raw", [b'"\xb2"', b'"\xb9"', b'"1\xb2"'])
def test_a_non_ascii_digit_if_match_is_400_not_500(env, raw):
    """`str.isdigit()` is true for superscripts and Eastern Arabic numerals, which
    `int()` then refuses — straight to a 500 before this fix.

    An HTTP header is bytes, and httpx will not encode a non-ASCII header *string*, so
    the header goes on as raw bytes via the tuple form. Only latin-1-representable code
    points can travel this way; the rest are covered by the direct test below, which
    is where the full set lives.
    """
    client, db, settings = env
    project = make_project(client, settings, "admin")
    sent = [(key.encode("ascii"), value.encode("ascii")) for key, value in headers(settings, "admin").items()]
    sent.append((b"if-match", raw))
    response = client.request(
        "PATCH", f"{PREFIX}/{project['id']}", json={"name": "Renamed"}, headers=sent
    )
    envelope(response, 400, code="IF_MATCH_INVALID")


def test_ascii_digits_are_still_accepted(env):
    client, _, settings = env
    project = make_project(client, settings, "admin")
    assert client.patch(
        f"{PREFIX}/{project['id']}", json={"name": "Renamed"}, headers=headers(settings, "admin", if_match=1)
    ).status_code == 200


def test_parse_if_match_rejects_unicode_digits_directly():
    from backend.app.platform.delivery.errors import DeliveryError

    class _Request:
        def __init__(self, value):
            self.headers = {"If-Match": value}

    for value in ('"²"', '"١"', '"１"'):
        assert value.strip('"').isdigit() is True  # the trap this guards
        with pytest.raises(DeliveryError) as raised:
            concurrency.parse_if_match(_Request(value))
        assert raised.value.code == "IF_MATCH_INVALID"
    assert concurrency.parse_if_match(_Request('"12"')) == 12


# --------------------------------------------------------------------------- #
# The leaked environment setting.
# --------------------------------------------------------------------------- #


def test_building_the_snapshot_leaves_the_environment_and_settings_untouched():
    """`contracts/_snapshot.py` used to set `SIGMA_*` and never restore it, which
    reconfigured every test that ran after `test_w4_contracts.py` — the sheet-sync
    worker tests among them."""
    from backend.app.config import get_settings
    from contracts._snapshot import SNAPSHOT_ENV, openapi_document

    before = dict(os.environ)
    # Prove restoration for a variable that was *absent* and one that was *present*:
    # the absent one must be deleted again, not left as an empty string.
    present = "SIGMA_APP_NAME"
    os.environ[present] = "Caller's own value"
    try:
        baseline = dict(os.environ)
        document = openapi_document()
        assert document["openapi"].startswith("3.")
        assert dict(os.environ) == baseline
        assert os.environ[present] == "Caller's own value"
        for name in SNAPSHOT_ENV:
            if name not in baseline:
                assert name not in os.environ, name
        # A cached Settings built from the placeholders must not outlive the call.
        assert get_settings.cache_info().currsize == 0
    finally:
        os.environ.pop(present, None)
        os.environ.update(before)
        get_settings.cache_clear()


def test_the_snapshot_does_not_disable_sheet_sync_for_later_tests():
    """The concrete symptom: the worker tests read `sheet_sync_enabled` from settings."""
    from backend.app.config import get_settings
    from contracts._snapshot import openapi_document

    before = dict(os.environ)
    os.environ["SIGMA_SHEET_SYNC_ENABLED"] = "true"
    get_settings.cache_clear()
    try:
        openapi_document()
        assert os.environ["SIGMA_SHEET_SYNC_ENABLED"] == "true"
        assert get_settings().sheet_sync_enabled is True
    finally:
        os.environ.pop("SIGMA_SHEET_SYNC_ENABLED", None)
        os.environ.update(before)
        get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# r4-1 — business validation preceded stale-version detection.
# --------------------------------------------------------------------------- #


def test_a_repeated_status_patch_with_the_original_if_match_is_412(assigned):
    """The review's case: `todo -> in_progress` sent twice with the first `If-Match`.

    The second request is *stale*, not an invalid transition — the caller simply has
    not re-read. Answering 409 `INVALID_TRANSITION` told it to look at state it had
    already moved past; 412 tells it the one thing that is actually true.
    """
    client, db, settings, pid, task = assigned
    # The fixture already moved the task `todo -> in_progress` at version 1.
    assert task["status"] == "in_progress" and task["version"] == 2
    repeat = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"status": "in_progress"},
        headers=headers(settings, "admin", if_match=1),
    )
    body = envelope(repeat, 412, code="VERSION_CONFLICT")
    assert body["error"]["details"] == {"current_version": 2}
    # Nothing moved, and the fresh request is still the state conflict it should be.
    db.expire_all()
    assert db.get(DeliveryTask, task["id"]).version == 2
    fresh = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"status": "in_progress"},
        headers=headers(settings, "admin", if_match=2),
    )
    envelope(fresh, 409, code="INVALID_TRANSITION")


def test_a_stale_if_match_beats_every_business_refusal(env):
    """Every `If-Match` write reports staleness first, whatever else is also wrong."""
    client, db, settings = env
    project = make_project(client, settings, "admin")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "viewer"), key="mx1")
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "Taken"}, headers=headers(settings, "admin", key="ms1")
        ),
        201,
    )
    other = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "Other"}, headers=headers(settings, "admin", key="ms2")
        ),
        201,
    )
    task = make_task(client, settings, pid, milestone_id=milestone["id"], key="tx1")
    committed = data_of(
        client.post(
            f"{PREFIX}/{pid}/tasks/{task['id']}/commit",
            json={},
            headers=headers(settings, "admin", if_match=task["version"]),
        ),
        200,
    )

    stale = 1  # every row below is past version 1 by now, except where noted
    members = data_of(client.get(f"{PREFIX}/{pid}/members", headers=headers(settings, "admin")), 200)
    creator = next(item for item in members["items"] if item["kind"] == "manager")

    # Each of these would otherwise answer with its business conflict first.
    cases = [
        # A committed task's weight is immutable — but the validator is stale.
        ("PATCH", f"{PREFIX}/{pid}/tasks/{task['id']}", {"weight": 9}, stale),
        # Already committed — `SCOPE_UNCHANGED` — but stale.
        ("POST", f"{PREFIX}/{pid}/tasks/{task['id']}/commit", {}, stale),
        # A non-empty milestone cannot be deleted — but stale.
        ("DELETE", f"{PREFIX}/{pid}/milestones/{milestone['id']}", None, 99),
        # That title is taken — but stale.
        ("PATCH", f"{PREFIX}/{pid}/milestones/{other['id']}", {"title": "Taken"}, 99),
        # The project's only manager cannot be demoted — but stale.
        ("PATCH", f"{PREFIX}/{pid}/members/{creator['id']}", {"kind": "member"}, 99),
    ]
    for method, path, body, version in cases:
        response = client.request(
            method,
            path,
            json=body if body is not None else None,
            headers=headers(settings, "admin", if_match=version),
        )
        envelope(response, 412, code="VERSION_CONFLICT")

    # And with the right version each one still gives its business refusal.
    envelope(
        client.patch(
            f"{PREFIX}/{pid}/tasks/{task['id']}",
            json={"weight": 9},
            headers=headers(settings, "admin", if_match=committed["version"]),
        ),
        409,
        code="WEIGHT_IMMUTABLE",
    )
    envelope(
        client.delete(
            f"{PREFIX}/{pid}/milestones/{milestone['id']}",
            headers=headers(settings, "admin", if_match=milestone["version"]),
        ),
        409,
        code="MILESTONE_NOT_EMPTY",
    )


def test_every_if_match_write_checks_the_version_before_business_state():
    """Structural: a new `If-Match` write must not forget the ordering."""
    from pathlib import Path as _Path

    delivery = _Path(__file__).resolve().parents[1] / "app" / "platform" / "delivery"
    for name in ("routes.py", "tasks.py"):
        text = (delivery / name).read_text()
        assert text.count("parse_if_match(request)") == text.count("require_current_version("), name


# --------------------------------------------------------------------------- #
# Integration review — a refusal must never leak state through its status.
# --------------------------------------------------------------------------- #


def _if_match_writes(
    pid: int, member_id: int, milestone_id: int, task_id: int, repo_link_id: int
) -> list[tuple]:
    """Every delivery write that takes `If-Match`, as `(method, path, body, extra)`.

    `scope/baseline` is the one that also requires `Idempotency-Key`, because it bumps
    the project row as well; without the key it would answer 400 before authorization
    and the case under test would never be reached.
    """
    return [
        ("PATCH", f"{PREFIX}/{pid}", {"name": "Renamed"}, {}),
        ("PATCH", f"{PREFIX}/{pid}/members/{member_id}", {"kind": "member"}, {}),
        ("DELETE", f"{PREFIX}/{pid}/members/{member_id}", None, {}),
        ("PATCH", f"{PREFIX}/{pid}/milestones/{milestone_id}", {"title": "Renamed"}, {}),
        ("DELETE", f"{PREFIX}/{pid}/milestones/{milestone_id}", None, {}),
        ("PATCH", f"{PREFIX}/{pid}/tasks/{task_id}", {"description": "Peek"}, {}),
        ("POST", f"{PREFIX}/{pid}/tasks/{task_id}/submit", {"note": ""}, {}),
        ("POST", f"{PREFIX}/{pid}/tasks/{task_id}/accept", {"note": ""}, {}),
        ("POST", f"{PREFIX}/{pid}/tasks/{task_id}/reopen", {"reason": "redo"}, {}),
        ("POST", f"{PREFIX}/{pid}/tasks/{task_id}/commit", {}, {}),
        ("POST", f"{PREFIX}/{pid}/tasks/{task_id}/uncommit", {"reason": "descope"}, {}),
        ("POST", f"{PREFIX}/{pid}/scope/baseline", {}, {"key": "outsider-baseline"}),
        ("DELETE", f"{PREFIX}/{pid}/repo-link/{repo_link_id}", None, {}),
    ]


def _assert_generic_404(response, where: str) -> None:
    """404 with the generic code and message, and no version anywhere in the body."""
    assert response.status_code == 404, (where, response.status_code, response.text)
    body = response.json()
    assert set(body) == {"data", "meta", "error"}, (where, body)
    assert body["data"] is None, (where, body)
    assert body["error"]["code"] == "HTTP_ERROR", (where, body)
    assert body["error"]["message"] == "Not found", (where, body)
    assert body["error"]["details"] == {}, (where, body)
    # The 412 leaks `current_version`; a 404 must leak nothing, in body or header.
    assert "current_version" not in response.text, (where, response.text)
    assert "version" not in response.text, (where, response.text)
    assert "ETag" not in response.headers, where


@pytest.fixture
def two_projects(env):
    """One populated project, plus a second with its own member, milestone and task."""
    client, db, settings = env
    first = make_project(client, settings, "admin", slug="alpha", key="p1")
    second = make_project(client, settings, "admin", slug="beta", key="p2")
    pid, other_pid = first["id"], second["id"]

    member = add_member(client, settings, pid, user_id(db, "viewer"), key="m1")
    add_member(client, settings, pid, user_id(db, "viewer2"), key="m2")
    milestone = data_of(
        client.post(
            f"{PREFIX}/{pid}/milestones", json={"title": "M"}, headers=headers(settings, "admin", key="ms1")
        ),
        201,
    )
    task = make_task(client, settings, pid, assignee=user_id(db, "viewer"), key="t1")
    repo_link = data_of(
        client.post(
            f"{PREFIX}/{pid}/repo-link",
            json={"provider": "github", "provider_repo_id": "R_alpha"},
            headers=headers(settings, "admin", key="r1"),
        ),
        201,
    )

    foreign_member = add_member(client, settings, other_pid, user_id(db, "viewer"), key="m3")
    foreign_milestone = data_of(
        client.post(
            f"{PREFIX}/{other_pid}/milestones",
            json={"title": "Elsewhere"},
            headers=headers(settings, "admin", key="ms2"),
        ),
        201,
    )
    foreign_task = make_task(client, settings, other_pid, title="Elsewhere", key="t2")
    return {
        "client": client,
        "db": db,
        "settings": settings,
        "pid": pid,
        "other_pid": other_pid,
        "member_id": member["id"],
        "milestone_id": milestone["id"],
        "task_id": task["id"],
        "repo_link_id": repo_link["id"],
        "foreign_member_id": foreign_member["id"],
        "foreign_milestone_id": foreign_milestone["id"],
        "foreign_task_id": foreign_task["id"],
    }


#: A version no row in these fixtures has reached, so every case below is *stale* as
#: well as unauthorized — which is the whole point: the 404 must win.
STALE = 99


def test_a_stale_if_match_from_an_unauthorized_actor_is_the_generic_404_never_412(two_projects):
    """r4-1 made staleness beat business refusals. It must **not** beat authorization:
    a 412 would confirm the object exists and hand back its live `current_version`,
    which is exactly what the generic 404 exists to withhold.

    Three kinds of actor who may not make the write, against every `If-Match` route:
    a Project Manager with no membership, a member who is not the assignee (on the two
    routes that authorize by assignment), and an authorized admin reaching for a child
    id that belongs to another project.
    """
    env_ = two_projects
    client, settings = env_["client"], env_["settings"]
    cases = _if_match_writes(
        env_["pid"], env_["member_id"], env_["milestone_id"], env_["task_id"], env_["repo_link_id"]
    )

    # 1. `manager2` is a `manager` account with no membership on this project: it
    #    cannot tell the project exists, so every route is the same 404.
    for method, path, body, extra in cases:
        response = client.request(
            method, path, json=body, headers=headers(settings, "manager2", if_match=STALE, **extra)
        )
        _assert_generic_404(response, f"outsider {method} {path}")

    # 2. A `viewer` member who is not the assignee, on the two routes that authorize by
    #    assignment. Non-assignment is an existence-style refusal (§4.3).
    for method, path, body in (
        ("PATCH", f"{PREFIX}/{env_['pid']}/tasks/{env_['task_id']}", {"description": "Not mine"}),
        ("POST", f"{PREFIX}/{env_['pid']}/tasks/{env_['task_id']}/submit", {"note": ""}),
    ):
        response = client.request(
            method, path, json=body, headers=headers(settings, "viewer2", if_match=STALE)
        )
        _assert_generic_404(response, f"non-assignee {method} {path}")

    # 3. An authorized admin, but the child id belongs to another project: containment
    #    is checked before the version, so this is a 404 and not a 412 either.
    foreign = [
        ("PATCH", f"{PREFIX}/{env_['pid']}/members/{env_['foreign_member_id']}", {"kind": "member"}),
        ("DELETE", f"{PREFIX}/{env_['pid']}/members/{env_['foreign_member_id']}", None),
        ("PATCH", f"{PREFIX}/{env_['pid']}/milestones/{env_['foreign_milestone_id']}", {"title": "X"}),
        ("DELETE", f"{PREFIX}/{env_['pid']}/milestones/{env_['foreign_milestone_id']}", None),
        ("PATCH", f"{PREFIX}/{env_['pid']}/tasks/{env_['foreign_task_id']}", {"description": "X"}),
        ("POST", f"{PREFIX}/{env_['pid']}/tasks/{env_['foreign_task_id']}/submit", {"note": ""}),
        ("POST", f"{PREFIX}/{env_['pid']}/tasks/{env_['foreign_task_id']}/accept", {"note": ""}),
        ("POST", f"{PREFIX}/{env_['pid']}/tasks/{env_['foreign_task_id']}/commit", {}),
    ]
    for method, path, body in foreign:
        response = client.request(
            method, path, json=body, headers=headers(settings, "admin", if_match=STALE)
        )
        _assert_generic_404(response, f"foreign child {method} {path}")


def test_an_authorized_actor_with_a_stale_if_match_still_gets_412(two_projects):
    """The control: the 404s above are authorization, not a blanket suppression of 412.
    The same stale header from someone who *may* make the write still reports the
    conflict, with the `current_version` the caller needs in order to re-read."""
    env_ = two_projects
    client, settings = env_["client"], env_["settings"]
    response = client.patch(
        f"{PREFIX}/{env_['pid']}", json={"name": "Renamed"}, headers=headers(settings, "admin", if_match=STALE)
    )
    body = envelope(response, 412, code="VERSION_CONFLICT")
    assert body["error"]["details"]["current_version"] >= 1

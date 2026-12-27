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


def test_the_integrity_rollback_replay_still_checks_task_authorization(assigned, monkeypatch):
    """The review's probe: force the receipt collision, unassign the task, and the
    rollback path must refuse instead of replaying 200."""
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

    # Reach the IntegrityError exit: both pre-conflict lookups miss (as they do when
    # the winner commits late), the handler re-applies and collides on the receipt's
    # own unique index — and by then the actor is no longer the assignee.
    real_receipt = concurrency._read_receipt
    calls = {"n": 0}

    def miss_until_rollback(session, actor_id, key, fingerprint):
        calls["n"] += 1
        if calls["n"] <= 2:
            session.execute(
                DeliveryTask.__table__.update()
                .where(DeliveryTask.id == task["id"])
                .values(assignee_user_id=None)
            )
            session.commit()
            return None
        return real_receipt(session, actor_id, key, fingerprint)

    monkeypatch.setattr(concurrency, "_read_receipt", miss_until_rollback)
    response = client.patch(
        f"{PREFIX}/{pid}/tasks/{task['id']}",
        json={"description": "Mine"},
        headers=headers(settings, "viewer", key="tp1", if_match=task["version"]),
    )
    envelope(response, 404)
    assert "Idempotency-Replayed" not in response.headers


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
    state = {"attempt": 0}
    real_lock = concurrency.lock_users

    def delete_actor_then_retry(session, user_ids, *, mode="share"):
        state["attempt"] += 1
        result = real_lock(session, user_ids, mode=mode)
        if state["attempt"] == 1:
            from backend.app.platform.delivery.cleanup import MembershipSetChanged

            session.execute(User.__table__.delete().where(User.id == admin_id))
            session.commit()
            raise MembershipSetChanged()
        return result

    monkeypatch.setattr("backend.app.routes.lock_users", delete_actor_then_retry)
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

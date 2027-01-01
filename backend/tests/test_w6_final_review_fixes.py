"""W6 pre-merge review: the published 403 excluded the real authentication refusals.

`DELIVERY_ERROR_RESPONSES` declared 403 as `DeliveryErrorEnvelope` alone, whose `code`
is the frozen `DeliveryErrorCode` union — so the **only** 403 body that could validate
against the published schema was `APPROVAL_REQUIRES_HUMAN_SESSION`. Every other 403 this
surface really emits comes from the generic auth paths (`auth.py` — a disabled account,
a missing or wrong CSRF token, the password-change gate) and carries `HTTP_ERROR`
through `main.http_exception_handler`, which is not a member of that union. OpenAPI
selects a response schema by **status**, so those bodies could not stay "undeclared"
underneath a coded declaration: the document published a schema the real responses fail.

The fix is a union at 403 — the same shape 422 has carried since the W4 round-3 review,
for the same reason — declared once in `DELIVERY_ERROR_RESPONSES` rather than per route,
so all 27 operations that publish a 403 (six of them document writes) gain it together.
Nothing about the runtime changes: no new code, no new body, no new header.

The three arms below send **real** requests and validate the **real** bodies against the
**published** schema of a document write, which is the only check that can tell a
declaration from a promise. The coded arm is the control: it passed before the fix, so a
failure of all three would mean "the schema matches nothing", not "the union is missing".
"""

from __future__ import annotations

import pytest

from backend.app.models import User
from backend.tests._w4_helpers import (
    PREFIX,
    env as env,  # noqa: PLC0414 -- pytest fixture export
    envelope,
    headers,
    make_project,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w4_review3_fixes import _matches
from backend.tests.test_w6_documents_api import create_document

#: The operations whose published 403 the review counted. Written out rather than
#: derived: the point of the sweep is that this list and the document agree, and a
#: derivation from the same document could only ever agree with itself.
DOCUMENT_WRITES = (
    ("post", PREFIX + "/{project_id}/documents"),
    ("post", PREFIX + "/{project_id}/documents/{document_id}/archive"),
    ("post", PREFIX + "/{project_id}/documents/{document_id}/unarchive"),
    ("put", PREFIX + "/{project_id}/documents/{document_id}/revisions"),
    ("post", PREFIX + "/{project_id}/documents/{document_id}/revisions/{revision_id}/decision"),
    ("post", PREFIX + "/{project_id}/documents/{document_id}/revisions/{revision_id}/restore"),
)

OTHER_403_OPERATIONS = (
    ("post", PREFIX),
    ("patch", PREFIX + "/{project_id}"),
    ("put", PREFIX + "/{project_id}/icon"),
    ("delete", PREFIX + "/{project_id}/icon"),
    ("post", PREFIX + "/{project_id}/members"),
    ("patch", PREFIX + "/{project_id}/members/{member_id}"),
    ("delete", PREFIX + "/{project_id}/members/{member_id}"),
    ("post", PREFIX + "/{project_id}/milestones"),
    ("patch", PREFIX + "/{project_id}/milestones/{milestone_id}"),
    ("delete", PREFIX + "/{project_id}/milestones/{milestone_id}"),
    ("post", PREFIX + "/{project_id}/repo-link"),
    ("delete", PREFIX + "/{project_id}/repo-link/{repo_link_id}"),
    ("post", PREFIX + "/{project_id}/scope/baseline"),
    ("post", PREFIX + "/{project_id}/tasks"),
    ("patch", PREFIX + "/{project_id}/tasks/{task_id}"),
    ("post", PREFIX + "/{project_id}/tasks/{task_id}/accept"),
    ("post", PREFIX + "/{project_id}/tasks/{task_id}/commit"),
    ("post", PREFIX + "/{project_id}/tasks/{task_id}/reopen"),
    ("post", PREFIX + "/{project_id}/tasks/{task_id}/submit"),
    ("post", PREFIX + "/{project_id}/tasks/{task_id}/uncommit"),
    ("get", "/api/v1/platform/reviews"),
)

#: The two envelopes a 403 on this surface can really carry: the generic refusal every
#: `HTTPException` renders, and the one coded delivery refusal.
EXPECTED_403_BRANCHES = {"HttpErrorEnvelope", "DeliveryErrorEnvelope"}


@pytest.fixture(scope="module")
def document() -> dict:
    from backend.app.main import create_app

    return create_app().openapi()


@pytest.fixture
def decision_env(env):
    """One project with one document, and the decision route's path and template.

    The decision route is the one document write that can answer with *all three* 403
    bodies: it refuses a bearer JWT with the coded `APPROVAL_REQUIRES_HUMAN_SESSION`
    before any lookup, and a cookie session reaches the two generic refusals in
    `_user_from_session_cookie`. One operation, three bodies, one published schema.
    """
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="pub403")
    created, _ = create_document(client, settings, project["id"], key="pub403-doc")
    path = (
        f"{PREFIX}/{project['id']}/documents/{created['document']['id']}"
        f"/revisions/{created['revision']['id']}/decision"
    )
    return client, db, settings, created["document"], path


def _declared_403(document: dict, method: str, template: str) -> dict:
    responses = document["paths"][template][method]["responses"]
    assert "403" in responses, (method, template)
    return responses["403"]["content"]["application/json"]["schema"]


def _assert_validates(body: dict, document: dict) -> None:
    schema = _declared_403(
        document,
        "post",
        PREFIX + "/{project_id}/documents/{document_id}/revisions/{revision_id}/decision",
    )
    assert _matches(body, schema, document), (body, schema)


# --------------------------------------------------------------------------- #
# The three real bodies, against the published schema of a document write.
# --------------------------------------------------------------------------- #


def test_a_disabled_account_403_validates_against_the_published_schema(decision_env, document):
    """`auth.py:265`. The session is established first and the account deactivated
    behind it, which is the live shape: a credential that was good when it was issued."""
    client, db, _settings, doc, path = decision_env
    csrf = cookie_login(client, "admin")
    db.execute(User.__table__.update().where(User.username == "admin").values(active=False))
    db.commit()
    # `expire_on_commit=False`: without this the request's `db.get(User, …)` would answer
    # from the identity map with the pre-deactivation row and the write would succeed.
    db.expire_all()

    response = client.post(
        path,
        json={"decision": "approved", "note": ""},
        headers={
            "If-Match": f'"{doc["version"]}"',
            "Idempotency-Key": "disabled-403",
            "X-CSRF-Token": csrf,
        },
    )
    body = envelope(response, 403)
    assert body["error"]["message"] == "Account is disabled"
    _assert_validates(body, document)


def test_a_csrf_403_validates_against_the_published_schema(decision_env, document):
    """`auth.py:267`, rendered by `main.http_exception_handler` — the refusal a browser
    actually meets when its CSRF token is stale."""
    client, _db, _settings, doc, path = decision_env
    cookie_login(client, "admin")

    response = client.post(
        path,
        json={"decision": "approved", "note": ""},
        headers={"If-Match": f'"{doc["version"]}"', "Idempotency-Key": "csrf-403"},
    )
    body = envelope(response, 403)
    assert body["error"]["message"] == "CSRF token missing or invalid"
    _assert_validates(body, document)


def test_the_coded_403_still_validates_against_the_published_schema(decision_env, document):
    """The control. This arm passed before the fix, so the other two failing is a
    missing branch and not a schema that matches nothing."""
    client, _db, settings, doc, path = decision_env

    response = client.post(
        path,
        json={"decision": "approved", "note": ""},
        headers=headers(settings, "admin", key="coded-403", if_match=doc["version"]),
    )
    body = envelope(response, 403, code="APPROVAL_REQUIRES_HUMAN_SESSION")
    _assert_validates(body, document)


def test_the_two_403_envelopes_are_mutually_exclusive(document):
    """The union is only worth declaring if a client can branch on it: `HTTP_ERROR` is
    absent from `DeliveryErrorCode`, so exactly one branch ever matches a given body."""
    schemas = document["components"]["schemas"]
    generic = schemas["HttpErrorBody"]["properties"]["code"]
    # pydantic renders a single-value Literal as `const`, not a one-element `enum`.
    assert generic.get("const") == "HTTP_ERROR" or generic.get("enum") == ["HTTP_ERROR"]
    coded = schemas["DeliveryErrorBody"]["properties"]["code"]["enum"]
    assert "HTTP_ERROR" not in coded, coded


# --------------------------------------------------------------------------- #
# The sweep: every operation that publishes a 403 publishes the union.
# --------------------------------------------------------------------------- #


def test_every_delivery_operation_that_can_403_declares_the_union(document):
    """Fails closed in both directions. A new write that declares the coded envelope
    alone is caught by the branch check; an operation that stops publishing a 403 at all
    is caught by the containment check against the reviewed inventory.
    """
    expected = set(DOCUMENT_WRITES) | set(OTHER_403_OPERATIONS)
    assert len(expected) == 27, len(expected)

    found: set[tuple[str, str]] = set()
    offenders: list[tuple[str, str, object]] = []
    for template, operations in document["paths"].items():
        if not template.startswith("/api/v1/platform/"):
            continue
        for method, operation in operations.items():
            if not isinstance(operation, dict) or "403" not in operation.get("responses", {}):
                continue
            found.add((method, template))
            schema = _declared_403(document, method, template)
            branches = schema.get("anyOf") or schema.get("oneOf")
            if branches is None:
                offenders.append((method, template, schema))
                continue
            names = {branch.get("$ref", "").rsplit("/", 1)[-1] for branch in branches}
            if names != EXPECTED_403_BRANCHES:
                offenders.append((method, template, sorted(names)))

    assert not offenders, offenders
    assert expected <= found, sorted(expected - found)


def test_the_six_document_writes_are_among_them(document):
    """Named separately because they are the half of the inventory the review called
    out: a document write refused by CSRF is the everyday case."""
    for method, template in DOCUMENT_WRITES:
        schema = _declared_403(document, method, template)
        branches = schema.get("anyOf") or schema.get("oneOf")
        assert branches is not None, (method, template, schema)
        names = {branch.get("$ref", "").rsplit("/", 1)[-1] for branch in branches}
        assert names == EXPECTED_403_BRANCHES, (method, template, sorted(names))

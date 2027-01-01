"""W6 round-3 minor finding: an undecodable JSON body is a refusal, not a 500.

Round 3 moved the decision and restore bodies out of FastAPI's hands so that containment
could come first (`test_w6_review3_fixes.py`): the routes declare no body parameter and
`routes._json_body` validates the raw bytes afterwards. That hand-rolled parser caught
`json.JSONDecodeError` only — but `json.loads` **decodes the bytes itself**, sniffing the
encoding from the first bytes (a UTF-16/32 BOM wins over UTF-8), so a body that is not
valid in the encoding its own first bytes declare raises `UnicodeDecodeError` *before* the
decoder ever runs. Neither `json.JSONDecodeError` nor `RequestValidationError`, it escaped
the route and became `INTERNAL_ERROR` — a 500 driven entirely by caller-supplied bytes.

The refusal has to be the same one the malformed-JSON branch gives, for two reasons that
agree: it is the same class of fault (these bytes are not a JSON document), and the sibling
parser in this very lane already answers exactly this question that way — a non-UTF-8
multipart text part is `MULTIPART_INVALID` at 422 (`multipart.py:352-357`), never a 400.
So both branches answer **422 `VALIDATION_ERROR`** with one `json_invalid` error, which is
row 29 of the §11 error inventory and needs no new code and no contract change.

Containment still comes first: the same undecodable body against a document the caller
cannot see is the generic 404, and the 422 above is the control that keeps that honest.

Synthetic data only, as everywhere in this suite: no fixture file is read.
"""

from __future__ import annotations

import pytest

from backend.tests._w4_helpers import (
    PREFIX,
    add_member,
    envelope,
    headers,
    make_project,
    user_id,
)
from backend.tests._w4_helpers import env as env  # noqa: PLC0414 -- pytest fixture export
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import create_document

MISSING_ID = 999_999

#: Bodies that `json.loads` cannot even decode, one per sniffing branch of
#: `json.detect_encoding`. The first is the round-3 review's own example: the UTF-16-LE BOM
#: makes the whole body UTF-16, and an odd byte count is then truncated data. The second
#: has no BOM and no NUL, so it is sniffed as UTF-8 and `\xff` is simply not a UTF-8 byte.
UNDECODABLE = {
    "utf16-bom": b'\xff\xfe{"x":1}',
    "stray-byte": b'{"note": "\xff\xfe"}',
}

#: Malformed but *decodable*, for the parity assertion: same refusal, different branch.
MALFORMED_JSON = b'{"note": '


@pytest.fixture
def two_project_env(env):
    """One project the caller manages, one it does not, and a document in each."""
    client, db, settings = env
    mine = make_project(client, settings, "admin", slug="m1-mine")["id"]
    theirs = make_project(client, settings, "admin", slug="m1-theirs")["id"]
    add_member(client, settings, mine, user_id(db, "manager"), kind="manager", key="m1-m1")
    ours, _ = create_document(client, settings, mine, title="Ours", key="m1-doc-mine")
    foreign, _ = create_document(client, settings, theirs, title="Theirs", key="m1-doc-theirs")
    return client, settings, mine, ours["document"], foreign["document"]


def _post(client, settings, csrf, route, *, project_id, document_id, revision_id, body, key):
    """One raw-bytes request per JSON write, with every *other* input correct.

    `Content-Type` says JSON and the body is sent as bytes, which is the only way to put
    an encoding fault on the wire — `json=` would encode valid UTF-8 whatever it is given.
    The `Idempotency-Key` and `If-Match` are valid so the body is the single fault; the
    decision route is cookie-only (§6), so it carries the session's CSRF token instead.
    """
    url = f"{PREFIX}/{project_id}/documents/{document_id}/revisions/{revision_id}/{route}"
    if route == "decision":
        sent = {"X-CSRF-Token": csrf, "Idempotency-Key": key}
    else:
        sent = headers(settings, "admin", key=key)
    return client.post(
        url, content=body, headers={**sent, "If-Match": '"1"', "Content-Type": "application/json"}
    )


# --------------------------------------------------------------------------- #
# The refusal itself
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("route", ["decision", "restore"])
@pytest.mark.parametrize("label", sorted(UNDECODABLE))
def test_m1_an_undecodable_body_is_the_controlled_refusal_not_a_500(
    two_project_env, route, label
):
    """Pre-fix both routes answered 500 `INTERNAL_ERROR` for these bytes."""
    client, settings, mine, ours, _foreign = two_project_env
    csrf = cookie_login(client, "admin")
    response = _post(
        client,
        settings,
        csrf,
        route,
        project_id=mine,
        document_id=ours["id"],
        revision_id=ours["latest_revision"]["id"],
        body=UNDECODABLE[label],
        key=f"m1-{route}-{label}",
    )
    body = envelope(response, 422, code="VALIDATION_ERROR")
    errors = body["error"]["details"]["errors"]
    assert [error["type"] for error in errors] == ["json_invalid"], errors
    assert errors[0]["loc"][0] == "body", errors
    # Nothing was written, so no validator may be published for the caller to retry with.
    assert "ETag" not in response.headers


@pytest.mark.parametrize("route", ["decision", "restore"])
@pytest.mark.parametrize("label", sorted(UNDECODABLE))
def test_m1_an_undecodable_body_answers_exactly_as_malformed_json_does(
    two_project_env, route, label
):
    """The finding's actual ask: one refusal for "these bytes are not a JSON document",
    whichever half of `json.loads` noticed. Only the decoder's position may differ."""
    client, settings, mine, ours, _foreign = two_project_env
    csrf = cookie_login(client, "admin")
    sent = {
        "project_id": mine,
        "document_id": ours["id"],
        "revision_id": ours["latest_revision"]["id"],
    }
    undecodable = _post(
        client, settings, csrf, route, body=UNDECODABLE[label], key=f"m1-p-{route}-{label}", **sent
    )
    malformed = _post(
        client, settings, csrf, route, body=MALFORMED_JSON, key=f"m1-q-{route}-{label}", **sent
    )
    assert undecodable.status_code == malformed.status_code
    left, right = undecodable.json()["error"], malformed.json()["error"]
    assert (left["code"], left["message"]) == (right["code"], right["message"])
    assert [error["type"] for error in left["details"]["errors"]] == [
        error["type"] for error in right["details"]["errors"]
    ]


# --------------------------------------------------------------------------- #
# Containment still comes first (§3.6)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("route", ["decision", "restore"])
@pytest.mark.parametrize("label", sorted(UNDECODABLE))
def test_m1_an_undecodable_body_is_still_404_for_a_missing_document(
    two_project_env, route, label
):
    """Pre-fix this was a 500, which told a prober the body had been looked at at all."""
    client, settings, mine, _ours, _foreign = two_project_env
    csrf = cookie_login(client, "admin")
    response = _post(
        client,
        settings,
        csrf,
        route,
        project_id=mine,
        document_id=MISSING_ID,
        revision_id=MISSING_ID,
        body=UNDECODABLE[label],
        key=f"m1-missing-{route}-{label}",
    )
    body = envelope(response, 404)
    assert body["error"]["message"] == "Not found"


@pytest.mark.parametrize("route", ["decision", "restore"])
@pytest.mark.parametrize("label", sorted(UNDECODABLE))
def test_m1_an_undecodable_body_is_still_404_for_a_cross_project_document(
    two_project_env, route, label
):
    """The document exists and the caller has authority on the project it asks under —
    only containment refuses, and it refuses before the bytes are decoded."""
    client, settings, mine, _ours, foreign = two_project_env
    csrf = cookie_login(client, "admin")
    response = _post(
        client,
        settings,
        csrf,
        route,
        project_id=mine,
        document_id=foreign["id"],
        revision_id=foreign["latest_revision"]["id"],
        body=UNDECODABLE[label],
        key=f"m1-foreign-{route}-{label}",
    )
    envelope(response, 404)

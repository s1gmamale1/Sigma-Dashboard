"""W6 round-3 review fixes: containment before **anything** (finding 3, prior I8).

Round 2 put containment ahead of `If-Match`, which closed the stale-validator leak but
left two earlier refusals in front of it.

* The two JSON writes declared a *validated* body (`payload: DecisionCreate`,
  `payload: RestoreCreate`). FastAPI reads and validates a declared body in the same pass
  that solves dependencies, so no dependency, however ordered, can be put in front of its
  422 — only declaring no body can. A caller probing for a document it may not see could
  therefore tell "no such document here" from "a document, but your body is wrong".
* `run_write` resolves the `Idempotency-Key` at `concurrency.py:960`, before the first
  statement any route's `perform` can run, so a blank or over-long key answered 400 for a
  document the caller cannot see — including the two body-less archive writes, which have
  no body to blame.

§3.6 wants exactly one answer for "no access or no such object": the generic 404, whatever
else the request got wrong. Every test below sends a request that is broken in **all** the
pre-containment ways at once — an invalid body, an over-long `Idempotency-Key` and a
wildcard `If-Match` — and asserts the answer is 404 for an invisible document and the
ordinary refusal for a visible one, so neither half can pass by answering 404 to
everything.

The shared behaviour of `concurrency.py` is untouched: the documents lane resolves
containment *before it enters the runner*, which is the only place the ordering can be
fixed without changing what W4 and W5 routes do.

Synthetic data only, as everywhere in this suite: no fixture file is read.
"""

from __future__ import annotations

import pytest

from backend.app.platform.delivery.concurrency import MAX_IDEMPOTENCY_KEY_LENGTH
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
from backend.tests.test_w6_documents_api import (
    create_document,
    multipart,
    upload_revision,
)

#: Broken in every way the parser, the body validator and the runner can see, so a route
#: that answers anything but 404 for an invisible document names which check it ran first.
LONG_KEY = "k" * (MAX_IDEMPOTENCY_KEY_LENGTH + 1)
WILDCARD = "*"
MISSING_ID = 999_999


@pytest.fixture
def two_project_env(env):
    """One project the caller manages, one it does not, and a document in each."""
    client, db, settings = env
    mine = make_project(client, settings, "admin", slug="r3-mine")["id"]
    theirs = make_project(client, settings, "admin", slug="r3-theirs")["id"]
    add_member(client, settings, mine, user_id(db, "manager"), kind="manager", key="r3-m1")
    ours, _ = create_document(client, settings, mine, title="Ours", key="r3-doc-mine")
    foreign, _ = create_document(client, settings, theirs, title="Theirs", key="r3-doc-theirs")
    return client, db, settings, mine, theirs, ours["document"], foreign["document"]


# --------------------------------------------------------------------------- #
# The sweep: every documents write, every pre-containment refusal, one answer
# --------------------------------------------------------------------------- #

#: name -> (visible status, visible code). The visible column is what the request's
#: *other* faults legitimately answer once containment has passed, and it is the control
#: that keeps the 404 column honest.
WRITES = {
    "decision": (422, "VALIDATION_ERROR"),
    "restore": (422, "VALIDATION_ERROR"),
    "archive": (400, "IDEMPOTENCY_KEY_INVALID"),
    "unarchive": (400, "IDEMPOTENCY_KEY_INVALID"),
    "revision": (400, "IDEMPOTENCY_KEY_INVALID"),
}


def _send(client, settings, csrf, name, *, project_id, document_id, revision_id, actor="admin"):
    """One deliberately broken request per write route, at the given ids."""
    base = f"{PREFIX}/{project_id}/documents/{document_id}"
    if name == "decision":
        # Cookie-only (§6), so this one carries the session's CSRF token instead of a
        # bearer header — `csrf` is whichever account the caller signed in as. `decision`
        # is not in the enum and the note is the wrong type.
        return client.post(
            f"{base}/revisions/{revision_id}/decision",
            json={"decision": "maybe", "note": 17},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": LONG_KEY, "If-Match": WILDCARD},
        )
    sent = headers(settings, actor, key=LONG_KEY, if_match=WILDCARD)
    if name == "restore":
        return client.post(
            f"{base}/revisions/{revision_id}/restore", json={"note": 17}, headers=sent
        )
    if name in {"archive", "unarchive"}:
        # No body at all: the over-long key is the only pre-containment fault available,
        # which is exactly why these two needed the fix as much as the JSON writes did.
        return client.post(f"{base}/{name}", headers=sent)
    body, content_type = multipart(b"second revision", filename="sow.txt")
    return client.put(f"{base}/revisions", content=body, headers={**sent, "Content-Type": content_type})


@pytest.mark.parametrize("name", sorted(WRITES))
def test_i3_a_missing_document_is_the_generic_404_whatever_else_is_broken(two_project_env, name):
    client, _db, settings, mine, _theirs, _ours, _foreign = two_project_env
    csrf = cookie_login(client, "admin")
    response = _send(
        client, settings, csrf, name, project_id=mine, document_id=MISSING_ID, revision_id=MISSING_ID
    )
    body = envelope(response, 404)
    assert body["error"]["message"] == "Not found"
    assert "ETag" not in response.headers


@pytest.mark.parametrize("name", sorted(WRITES))
def test_i3_a_cross_project_document_is_the_generic_404_whatever_else_is_broken(
    two_project_env, name
):
    """The document exists and the caller has authority on the project it asks under —
    only containment refuses, and it has to refuse first."""
    client, _db, settings, mine, _theirs, _ours, foreign = two_project_env
    csrf = cookie_login(client, "admin")
    response = _send(
        client,
        settings,
        csrf,
        name,
        project_id=mine,
        document_id=foreign["id"],
        revision_id=foreign["latest_revision"]["id"],
    )
    envelope(response, 404)


@pytest.mark.parametrize("name", sorted(WRITES))
def test_i3_the_same_broken_request_is_not_a_404_for_a_visible_document(two_project_env, name):
    """The control. Without it the sweep above would pass on a route that 404s always."""
    client, _db, settings, mine, _theirs, ours, _foreign = two_project_env
    csrf = cookie_login(client, "admin")
    status, code = WRITES[name]
    response = _send(
        client,
        settings,
        csrf,
        name,
        project_id=mine,
        document_id=ours["id"],
        revision_id=ours["latest_revision"]["id"],
    )
    envelope(response, status, code=code)


@pytest.mark.parametrize("name", ["decision", "restore"])
def test_i3_a_revision_from_another_document_is_the_generic_404(two_project_env, name):
    """Containment is resolved for **both** ids before the body: the document is this
    caller's, the revision is not this document's."""
    client, _db, settings, mine, _theirs, ours, foreign = two_project_env
    csrf = cookie_login(client, "admin")
    response = _send(
        client,
        settings,
        csrf,
        name,
        project_id=mine,
        document_id=ours["id"],
        revision_id=foreign["latest_revision"]["id"],
    )
    envelope(response, 404)


# --------------------------------------------------------------------------- #
# The named combinations the round-3 brief asks for, spelled out
# --------------------------------------------------------------------------- #


def test_i3_an_invalid_decision_body_alone_is_still_404_for_a_missing_document(two_project_env):
    """Headers correct, body wrong: pre-fix this was FastAPI's 422, because a declared
    body is validated in the same pass that solves dependencies."""
    client, _db, settings, mine, _theirs, _ours, _foreign = two_project_env
    csrf = cookie_login(client, "admin")
    response = client.post(
        f"{PREFIX}/{mine}/documents/{MISSING_ID}/revisions/{MISSING_ID}/decision",
        json={"decision": "maybe"},
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": "r3-ok", "If-Match": '"1"'},
    )
    envelope(response, 404)


def test_i3_an_invalid_restore_body_alone_is_still_404_for_a_missing_document(two_project_env):
    client, _db, settings, mine, _theirs, _ours, _foreign = two_project_env
    response = client.post(
        f"{PREFIX}/{mine}/documents/{MISSING_ID}/revisions/{MISSING_ID}/restore",
        json={"note": 17},
        headers=headers(settings, "admin", key="r3-ok2", if_match=1),
    )
    envelope(response, 404)


@pytest.mark.parametrize("key", ["   ", LONG_KEY], ids=["blank", "over-long"])
def test_i3_a_bad_idempotency_key_is_still_404_for_a_missing_document(two_project_env, key):
    """A blank key is `IDEMPOTENCY_KEY_REQUIRED` and an over-long one
    `IDEMPOTENCY_KEY_INVALID`; both are raised by the runner before `perform`."""
    client, _db, settings, mine, _theirs, _ours, _foreign = two_project_env
    response = client.post(
        f"{PREFIX}/{mine}/documents/{MISSING_ID}/revisions/{MISSING_ID}/restore",
        json={"note": "fine"},
        headers=headers(settings, "admin", key=key, if_match=1),
    )
    envelope(response, 404)


def test_i3_a_bad_idempotency_key_still_refuses_a_visible_document(two_project_env):
    """The control for the pair above."""
    client, _db, settings, mine, _theirs, ours, _foreign = two_project_env
    response = client.post(
        f"{PREFIX}/{mine}/documents/{ours['id']}/revisions/"
        f"{ours['latest_revision']['id']}/restore",
        json={"note": "fine"},
        headers=headers(settings, "admin", key="   ", if_match=ours["version"]),
    )
    envelope(response, 400, code="IDEMPOTENCY_KEY_REQUIRED")


@pytest.mark.parametrize("if_match", [None, WILDCARD, '"9"'], ids=["absent", "wildcard", "stale"])
def test_i3_a_bad_if_match_is_still_404_for_a_missing_document(two_project_env, if_match):
    """428, 400 and 412 respectively for a document the caller can see — all three are
    the generic 404 for one it cannot."""
    client, _db, settings, mine, _theirs, _ours, _foreign = two_project_env
    sent = headers(settings, "admin", key="r3-ifmatch", if_match=if_match)
    response = client.post(f"{PREFIX}/{mine}/documents/{MISSING_ID}/archive", headers=sent)
    envelope(response, 404)


@pytest.mark.parametrize(
    ("if_match", "status", "code"),
    [
        (None, 428, "IF_MATCH_REQUIRED"),
        (WILDCARD, 400, "IF_MATCH_INVALID"),
        ('"9"', 412, "VERSION_CONFLICT"),
    ],
    ids=["absent", "wildcard", "stale"],
)
def test_i3_a_bad_if_match_still_refuses_a_visible_document(two_project_env, if_match, status, code):
    client, _db, settings, mine, _theirs, ours, _foreign = two_project_env
    sent = headers(settings, "admin", key=f"r3-live-{status}", if_match=if_match)
    response = client.post(f"{PREFIX}/{mine}/documents/{ours['id']}/archive", headers=sent)
    envelope(response, status, code=code)


def test_i3_an_unauthorized_project_is_404_before_the_body_for_every_write(two_project_env):
    """The outer half: a caller with no authority on the project never reaches the body
    either, so the foreign project's own document id is no more informative."""
    client, _db, settings, _mine, theirs, _ours, foreign = two_project_env
    csrf = cookie_login(client, "manager")
    for name in sorted(WRITES):
        response = _send(
            client,
            settings,
            csrf,
            name,
            project_id=theirs,
            document_id=foreign["id"],
            revision_id=foreign["latest_revision"]["id"],
            actor="manager",
        )
        assert response.status_code == 404, (name, response.status_code, response.text)


# --------------------------------------------------------------------------- #
# The writes that were already correct stay correct
# --------------------------------------------------------------------------- #


def test_i3_a_create_still_validates_its_multipart_body_for_a_visible_project(two_project_env):
    """A create has no document id, so only project authority is containment — and it has
    always run first. The body refusal must still be reachable."""
    client, _db, settings, mine, _theirs, _ours, _foreign = two_project_env
    _data, response = create_document(
        client, settings, mine, title="", key="r3-blank-title", status_code=422, code="VALIDATION_ERROR"
    )
    assert response.status_code == 422


def test_i3_a_revision_upload_of_a_visible_document_still_succeeds(two_project_env):
    """The whole lane still works end to end once nothing is broken."""
    client, _db, settings, mine, _theirs, ours, _foreign = two_project_env
    data, _response = upload_revision(
        client, settings, mine, ours["id"], ours["version"], key="r3-good-revision"
    )
    assert data["document"]["revision_count"] == 2
    assert data["document"]["latest_revision_no"] == 2

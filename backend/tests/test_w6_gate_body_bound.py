"""W6 gate I2: the decision and restore bodies are read under a bound, not buffered.

Both routes used to call `await request.body()`, which reads the whole request into
memory before anything is measured — a 256 MiB body raised RSS by 783 MB in Raphael's
full-W6 gate. The two uploads have been streamed-and-bounded since §5.4; these two JSON
writes were the only body-carrying routes in the lane that were not.

What is asserted here, in the order the rule is stated:

* **(a)** A body at `MAX_JSON_BODY_BYTES + 1`, and a multi-MiB body sent chunked with no
  `Content-Length` at all, get the **identical** refusal on *both* routes — and that
  refusal is byte-for-byte the one the model itself answers for an over-long `note`,
  which is the only thing a body that large can be.
* **(b)** The read is bounded rather than buffered: the test's own body generator records
  exactly how many bytes the route pulled, and a multi-MiB arm must stop inside the bound
  plus at most one chunk.
* **(c)** Containment still comes first: a caller who may not write this document gets the
  generic 404 with **zero** body bytes read, never the size refusal.
* **(d)** The ordinary paths and the idempotency replay are unchanged.

`Request.stream` is patched for the same reason `test_w6_upload_ordering` patches it:
`TestClient` hands the whole body to the app in one `http.request` message, so an
unpatched client cannot show an incremental refusal at all — every arm would read the
whole body and "pass" for exactly the wrong reason. The fixture and the lazy body are
imported from that module rather than copied.
"""

from __future__ import annotations

import pytest

from backend.app.platform.documents import limits
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    env as env,
    envelope,
    headers,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import create_document, upload_revision
from backend.tests.test_w6_upload_ordering import (  # noqa: PLC0414 -- pytest fixture exports
    CHUNK,
    LazyBody,
    streamed as streamed,
)

#: The §11 derivation, spelled out here rather than imported, so these tests depend on
#: the *rule* and not on the constant they are checking: a `note` is at most 2000 bytes
#: of UTF-8, one source byte costs at most six inside a JSON string (`\uXXXX` for a C0
#: control), and the rest of either object is well under the fixed slack.
BODY_CAP = 512 + limits.JSON_ESCAPE_FACTOR * limits.MAX_NOTE_BYTES

#: Several MiB, which is what the finding was about. Nothing this large is ever
#: materialized: the generator stops the instant the route stops asking.
HUGE = 8 * 1024 * 1024

#: The one refusal both routes must answer, whatever crossed the bound.
NOTE_ERRORS = [
    {
        "type": "value_error",
        "loc": ["body", "note"],
        "msg": f"Value error, must be at most {limits.MAX_NOTE_BYTES} bytes of UTF-8",
    }
]


# --------------------------------------------------------------------------- #
# Bodies and drivers
# --------------------------------------------------------------------------- #


def decision_body(filler: int) -> LazyBody:
    """`{"decision": "approved", "note": "<filler spaces>"}`, produced on demand.

    The filler is spaces, which are ordinary characters inside a JSON string, so a body
    that comes in *under* the bound is a valid decision and the arms differ only in size.
    """
    return LazyBody(b'{"decision":"approved","note":"', filler, b'"}')


def restore_body(filler: int) -> LazyBody:
    return LazyBody(b'{"note":"', filler, b'"}')


def sized(build, total: int) -> LazyBody:
    """A body whose encoded length is exactly `total` bytes."""
    probe = build(0)
    body = build(total - len(probe.prefix) - len(probe.suffix))
    assert body.declared_length == total
    return body


@pytest.fixture
def documents(env):
    """A project with one document, plus a plain member who may not write it."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="bound")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager2"), kind="member", key="bound-m1")
    created, _ = create_document(client, settings, pid, key="bound-d1")
    document = created["document"]
    return client, db, settings, pid, document


def _url(route: str, pid: int, document: dict) -> str:
    return (
        f"{PREFIX}/{pid}/documents/{document['id']}"
        f"/revisions/{document['latest_revision']['id']}/{route}"
    )


def _send(
    client,
    settings,
    pid,
    document,
    streamed,
    body,
    *,
    route,
    actor="admin",
    key,
    declared=False,
):
    """Issue the write with `body` as the streamed request body.

    The httpx request itself carries no payload — `Request.stream` is what the route
    reads — so `Content-Length` is set explicitly when the arm wants the declared-length
    gate and is **removed** otherwise, which is the "chunked, no declared length" half of
    the rule the finding names.
    """
    # Released first: a previous arm's body must not be handed to this arm's cookie login.
    streamed.pop("body", None)
    if route == "decision":
        # A decision is cookie-session-only (§5.5), so this arm authenticates that way.
        csrf = cookie_login(client, actor)
        sent = {
            "If-Match": f'"{document["version"]}"',
            "Idempotency-Key": key,
            "X-CSRF-Token": csrf,
            "Content-Type": "application/json",
        }
    else:
        sent = headers(settings, actor, key=key, if_match=document["version"])
        sent["Content-Type"] = "application/json"
    # Only now: every request before this one — the cookie login's own JSON body — must
    # still read its real body, or the patch would break the setup rather than the route.
    streamed["body"] = body
    request = client.build_request("POST", _url(route, pid, document), headers=sent)
    if declared:
        request.headers["Content-Length"] = str(body.declared_length)
    elif "content-length" in request.headers:
        del request.headers["content-length"]
    # Proved, not described: the chunked arms must carry no declared length at all, or
    # they would be exercising the header gate a second time instead of the running total.
    assert declared or "content-length" not in request.headers, dict(request.headers)
    return client.send(request)


def _assert_note_refusal(response):
    """The refusal, asserted as a whole envelope rather than field by field."""
    refusal = envelope(response, 422, code="VALIDATION_ERROR")
    assert refusal == {
        "data": None,
        "meta": {},
        "error": {
            "code": "VALIDATION_ERROR",
            "message": "Request validation failed",
            "details": {"errors": NOTE_ERRORS},
        },
    }, response.text
    # Raised while the body was still arriving, so the unread remainder must never be
    # read as the next request on this connection (§5.4c).
    assert response.headers.get("Connection") == "close", dict(response.headers)
    return refusal


ROUTES = ("decision", "restore")
BUILDERS = {"decision": decision_body, "restore": restore_body}


# --------------------------------------------------------------------------- #
# The bound itself
# --------------------------------------------------------------------------- #


def test_the_bound_is_the_note_cap_fully_escaped_plus_fixed_slack():
    """One constant, derived from §11, so the published cap and the enforced one cannot
    drift — and large enough that no body a client may legitimately send reaches it."""
    assert limits.MAX_JSON_BODY_BYTES == BODY_CAP


# --------------------------------------------------------------------------- #
# (a) Over the bound — the identical refusal, on both routes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("route", ROUTES)
def test_a_body_one_byte_over_the_bound_is_the_note_refusal(documents, streamed, route):
    client, _db, settings, pid, document = documents
    body = sized(BUILDERS[route], BODY_CAP + 1)
    response = _send(
        client, settings, pid, document, streamed, body, route=route, key=f"over-{route}"
    )
    # Exactly the bound plus the byte that crossed it: nothing is read past the refusal.
    # Asserted *before* the envelope, because the envelope alone cannot tell a bounded
    # read from a buffered one — the model answers the same 422 either way.
    assert body.sent == BODY_CAP + 1, body.sent
    _assert_note_refusal(response)


@pytest.mark.parametrize("route", ROUTES)
def test_a_multi_mib_chunked_body_with_no_content_length_is_the_same_refusal(
    documents, streamed, route
):
    """The half no `Content-Length` gate can cover: the running total is the enforcement."""
    client, _db, settings, pid, document = documents
    body = BUILDERS[route](HUGE)
    response = _send(
        client, settings, pid, document, streamed, body, route=route, key=f"huge-{route}"
    )
    # (b) Bounded, not buffered: the bound plus at most one chunk of slack, against a
    # body that offered 8 MiB. `await request.body()` would have pulled all of it.
    assert body.sent <= BODY_CAP + 1 + CHUNK, body.sent
    assert body.sent < body.declared_length // 100, "the read must not be the whole body"
    _assert_note_refusal(response)


@pytest.mark.parametrize("route", ROUTES)
def test_a_declared_length_over_the_bound_is_refused_before_any_byte(
    documents, streamed, route
):
    """Honoured early — and never trusted alone: the arm above carries none at all."""
    client, _db, settings, pid, document = documents
    body = BUILDERS[route](HUGE)
    response = _send(
        client,
        settings,
        pid,
        document,
        streamed,
        body,
        route=route,
        key=f"declared-{route}",
        declared=True,
    )
    assert body.sent == 0, "no body byte may be read once the declared length is over"
    _assert_note_refusal(response)


@pytest.mark.parametrize("route", ROUTES)
def test_the_bound_refusal_is_byte_for_byte_the_models_own_note_refusal(
    documents, streamed, route
):
    """The two refusals are indistinguishable, which is what makes the bound invisible to
    a client: a `note` past 2000 bytes answers the same thing whether the model caught it
    or the read stopped on the byte that crossed the bound (the §5.4 M1 discipline)."""
    client, _db, settings, pid, document = documents
    # A 2001-byte note: under the bound, so the body is read in full and the model
    # refuses it exactly as it always has.
    from_model = _send(
        client,
        settings,
        pid,
        document,
        streamed,
        BUILDERS[route](limits.MAX_NOTE_BYTES + 1),
        route=route,
        key=f"model-{route}",
    )
    assert from_model.status_code == 422, from_model.text
    from_bound = _send(
        client,
        settings,
        pid,
        document,
        streamed,
        sized(BUILDERS[route], BODY_CAP + 1),
        route=route,
        key=f"bound-{route}",
    )
    assert from_bound.json() == from_model.json(), (from_bound.text, from_model.text)
    assert from_bound.status_code == from_model.status_code


# --------------------------------------------------------------------------- #
# (c) Containment before the body
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("route", ROUTES)
def test_an_unauthorized_caller_with_an_oversized_body_is_404_unread(
    documents, streamed, route
):
    """The control that the 422 column is not "refuse everything": a project `member`
    holds no write authority here, so the generic 404 must come first and **no** body
    byte may be read — the size refusal would confirm the document exists."""
    client, _db, settings, pid, document = documents
    body = BUILDERS[route](HUGE)
    response = _send(
        client,
        settings,
        pid,
        document,
        streamed,
        body,
        route=route,
        actor="manager2",
        key=f"denied-{route}",
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "HTTP_ERROR"
    assert body.sent == 0


# --------------------------------------------------------------------------- #
# (d) Nothing under the bound changed
# --------------------------------------------------------------------------- #


def test_a_decision_under_the_bound_still_succeeds_and_replays(documents, streamed):
    client, _db, settings, pid, document = documents
    body = decision_body(len("needs review"))
    first = _send(
        client, settings, pid, document, streamed, body, route="decision", key="happy-dec"
    )
    data = envelope(first, 200)["data"]
    assert data["approval"]["decision"] == "approved"
    assert first.headers.get("Idempotency-Replayed") is None
    replay = _send(
        client,
        settings,
        pid,
        document,
        streamed,
        decision_body(len("needs review")),
        route="decision",
        key="happy-dec",
    )
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert envelope(replay, 200)["data"]["approval"]["id"] == data["approval"]["id"]


def test_a_restore_under_the_bound_still_succeeds_and_replays(documents, streamed):
    client, _db, settings, pid, document = documents
    # A second revision, so the first one is no longer the latest and may be restored.
    upload_revision(
        client, settings, pid, document["id"], document["version"], key="bound-rev2"
    )
    document = {**document, "version": document["version"] + 1}
    first = _send(
        client,
        settings,
        pid,
        document,
        streamed,
        restore_body(len("reverting")),
        route="restore",
        key="happy-res",
    )
    data = envelope(first, 201)["data"]
    assert data["revision"]["restored_from_revision_id"] == document["latest_revision"]["id"]
    assert first.headers.get("Idempotency-Replayed") is None
    replay = _send(
        client,
        settings,
        pid,
        document,
        streamed,
        restore_body(len("reverting")),
        route="restore",
        key="happy-res",
    )
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert envelope(replay, 201)["data"]["revision"]["id"] == data["revision"]["id"]


def test_a_note_at_exactly_its_cap_is_accepted(documents, streamed):
    """The bound must not over-refuse: the largest legitimate `note` still goes through,
    including when every one of its bytes costs six inside the JSON string."""
    client, _db, settings, pid, document = documents
    note = "\x01" * limits.MAX_NOTE_BYTES
    # One C0 control per byte, written as a six-character escape: six JSON bytes for
    # one source byte, which is the worst case `JSON_ESCAPE_FACTOR` is set from.
    payload = b'{"decision":"approved","note":"' + b"\\u0001" * limits.MAX_NOTE_BYTES + b'"}'
    assert len(payload) <= BODY_CAP, len(payload)
    body = LazyBody(payload, 0, b"")
    response = _send(
        client, settings, pid, document, streamed, body, route="decision", key="maximal-note"
    )
    data = envelope(response, 200)["data"]
    assert data["approval"]["note"] == note

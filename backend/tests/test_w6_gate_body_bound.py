"""W6 gate I2: the decision and restore bodies are read under a bound, not buffered.

Both routes used to call `await request.body()`, which reads the whole request into
memory before anything is measured — a 256 MiB body raised RSS by 783 MB in Raphael's
full-W6 gate. The two uploads have been streamed-and-bounded since §5.4; these two JSON
writes were the only body-carrying routes in the lane that were not.

The bound is a **memory guard on the transport, not the note limit** (r10 review). It was
first written as arithmetic over a maximal UTF-8 body, which refused legitimate ones:
`json.loads` decodes the bytes itself, so a client may send UTF-16 or UTF-32 — a maximal
note is ~24 KB as UTF-16 JSON and ~48 KB as UTF-32 — and insignificant whitespace is legal
between any two tokens. It is now a flat 64 KiB, and §11's 2000-bytes-of-UTF-8 note rule
still runs on the parsed body, unchanged.

What is asserted here, in the order the rule is stated:

* **(a)** A body at `MAX_JSON_BODY_BYTES + 1`, and a multi-MiB body sent chunked with no
  `Content-Length` at all, get the **identical** refusal on *both* routes — and that
  refusal is byte-for-byte the one the model itself answers for an over-long `note`.
* **(b)** The read is bounded rather than buffered: the test's own body generator records
  exactly how many bytes the route pulled, and a multi-MiB arm must stop inside the bound
  plus at most one chunk.
* **(c)** Containment still comes first: a caller who may not write this document gets the
  generic 404 with **zero** body bytes read, never the size refusal.
* **(d)** The ordinary paths and the idempotency replay are unchanged — and so is every
  *legitimate* body the guard must not refuse: a maximal note as UTF-16 JSON, as UTF-32
  JSON and padded with ~40 KB of insignificant whitespace, each answered exactly as the
  compact UTF-8 body carrying the same note is.

`Request.stream` is patched for the same reason `test_w6_upload_ordering` patches it:
`TestClient` hands the whole body to the app in one `http.request` message, so an
unpatched client cannot show an incremental refusal at all — every arm would read the
whole body and "pass" for exactly the wrong reason. The fixture and the lazy body are
imported from that module rather than copied.
"""

from __future__ import annotations

import json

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

#: The guard, spelled out here rather than imported, so these tests depend on the *rule*
#: — a fixed, generous 64 KiB of transport headroom — and not on the constant they check.
BODY_CAP = 64 * 1024

#: The largest `note` §11 permits: 2000 bytes of UTF-8. Every byte is a C0 control, so
#: `json.dumps` writes each as a six-character `\uXXXX` escape — the worst legal case, and
#: the one the guard's headroom is stated against.
MAXIMAL_NOTE = "\x01" * limits.MAX_NOTE_BYTES

#: How far the whitespace arm pads a compact UTF-8 body. Well over the old derived bound
#: of 12,512 and well under the guard: insignificant whitespace is legal between any two
#: JSON tokens, so this body is as legitimate as the compact one it is built from.
WHITESPACE_BODY_BYTES = 40 * 1024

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


def payload_for(route: str, note: str) -> dict:
    """The smallest accepted object each route takes, carrying `note`."""
    return {"decision": "approved", "note": note} if route == "decision" else {"note": note}


def encoded(route: str, note: str, *, encoding: str) -> bytes:
    """One route's body in `encoding`, ASCII-escaped — the worst legal case.

    Python's `utf-16` and `utf-32` codecs emit a BOM, which is what `json.detect_encoding`
    keys off; `json.loads` then decodes the bytes itself, which is exactly why a UTF-8 byte
    count is not a bound on what a client may legitimately send.
    """
    return json.dumps(payload_for(route, note), ensure_ascii=True).encode(encoding)


def whitespace_padded(route: str, note: str, *, total: int) -> bytes:
    """A compact UTF-8 body padded to `total` bytes with insignificant whitespace.

    The spaces go *before* the closing brace, between two tokens, so they are not part of
    the `note` and the parsed object is identical to the compact body's.
    """
    compact = json.dumps(payload_for(route, note), ensure_ascii=True).encode()
    padded = compact[:-1] + b" " * (total - len(compact)) + b"}"
    assert len(padded) == total and json.loads(padded) == json.loads(compact)
    return padded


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

#: The two non-UTF-8 encodings `json.loads` sniffs from a BOM. Both are legal JSON on the
#: wire and both blow past a ceiling derived from a maximal body's UTF-8 length.
ENCODINGS = ("utf-16", "utf-32")

#: What each route answers a body it accepts.
ACCEPTED_STATUS = {"decision": 200, "restore": 201}


def target(client, settings, pid, streamed, *, route, key) -> dict:
    """A **fresh** document, ready for `route`.

    Each accepted arm needs its own: a revision carries only one decision (409
    `REVISION_ALREADY_DECIDED`), so two accepted decisions cannot share a document, and a
    restore needs a revision that is no longer the latest.

    The holder is released first for the same reason `_send` releases it: these setup
    uploads must read their own real bodies, not the previous arm's lazy generator.
    """
    streamed.pop("body", None)
    created, _ = create_document(client, settings, pid, title=f"Doc {key}", key=f"mk-{key}")
    document = created["document"]
    if route == "restore":
        upload_revision(
            client, settings, pid, document["id"], document["version"], key=f"rev-{key}"
        )
        document = {**document, "version": document["version"] + 1}
    return document


def _accepted(response, route: str) -> dict:
    """The part of an accepted response that must not depend on how the body was encoded.

    Ids, timestamps and the document itself differ per arm — each arm writes its own
    document — so the comparison is over what the body actually said.
    """
    data = envelope(response, ACCEPTED_STATUS[route])["data"]
    if route == "decision":
        approval = data["approval"]
        return {"decision": approval["decision"], "note": approval["note"]}
    revision = data["revision"]
    return {
        "note": revision["note"],
        "restored": revision["restored_from_revision_id"] is not None,
    }


# --------------------------------------------------------------------------- #
# The bound itself
# --------------------------------------------------------------------------- #


def test_the_bound_is_a_fixed_64_kib_memory_guard():
    """A flat 64 KiB, not arithmetic over a maximal UTF-8 body."""
    assert limits.MAX_JSON_BODY_BYTES == BODY_CAP == 65_536


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("encoding", ENCODINGS)
def test_the_guard_clears_the_worst_legal_encoding_of_a_maximal_body(route, encoding):
    """The headroom claim, measured rather than asserted: the largest body §11 permits,
    in the widest encoding `json.loads` accepts, with every character escaped — and the
    bound derived from its UTF-8 length, which this replaced, refuses all of them."""
    body = encoded(route, MAXIMAL_NOTE, encoding=encoding)
    assert len(body) < limits.MAX_JSON_BODY_BYTES, (encoding, len(body))
    assert len(body) > 512 + limits.JSON_ESCAPE_FACTOR * limits.MAX_NOTE_BYTES, len(body)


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


# --------------------------------------------------------------------------- #
# (d) The legitimate bodies the guard must not refuse (r10 review)
# --------------------------------------------------------------------------- #


def _send_raw(client, settings, pid, streamed, raw: bytes, *, route, key, arm):
    """One accepted arm: a fresh document, then `raw` as the whole streamed body."""
    document = target(client, settings, pid, streamed, route=route, key=f"{arm}-{key}")
    body = LazyBody(raw, 0, b"")
    response = _send(
        client, settings, pid, document, streamed, body, route=route, key=f"{arm}-{key}"
    )
    # The whole body was read: nothing here is over the guard, so nothing may stop short.
    assert body.sent == len(raw), (body.sent, len(raw))
    return response


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("encoding", ENCODINGS)
def test_a_maximal_note_sent_as_utf16_or_utf32_json_is_accepted(
    documents, streamed, route, encoding
):
    """The r10 finding: `json.loads` decodes the bytes itself, so a 2000-byte note sent as
    UTF-16 or UTF-32 JSON is a legitimate body measuring far more than 2000 bytes on the
    wire — and must be answered exactly as the compact UTF-8 body carrying it is."""
    client, _db, settings, pid, _document = documents
    wide = _send_raw(
        client,
        settings,
        pid,
        streamed,
        encoded(route, MAXIMAL_NOTE, encoding=encoding),
        route=route,
        key=f"{encoding}-{route}",
        arm="wide",
    )
    compact = _send_raw(
        client,
        settings,
        pid,
        streamed,
        encoded(route, MAXIMAL_NOTE, encoding="utf-8"),
        route=route,
        key=f"{encoding}-{route}",
        arm="compact",
    )
    assert _accepted(wide, route) == _accepted(compact, route)
    assert _accepted(wide, route)["note"] == MAXIMAL_NOTE


@pytest.mark.parametrize("route", ROUTES)
def test_a_body_padded_with_insignificant_whitespace_is_accepted(documents, streamed, route):
    """The other half of the finding: whitespace between tokens is legal JSON and says
    nothing about the note, so ~40 KB of it is still a body the guard must let through."""
    client, _db, settings, pid, _document = documents
    note = "needs review"
    padded = _send_raw(
        client,
        settings,
        pid,
        streamed,
        whitespace_padded(route, note, total=WHITESPACE_BODY_BYTES),
        route=route,
        key=f"pad-{route}",
        arm="padded",
    )
    compact = _send_raw(
        client,
        settings,
        pid,
        streamed,
        encoded(route, note, encoding="utf-8"),
        route=route,
        key=f"pad-{route}",
        arm="compact",
    )
    assert _accepted(padded, route) == _accepted(compact, route)
    assert _accepted(padded, route)["note"] == note

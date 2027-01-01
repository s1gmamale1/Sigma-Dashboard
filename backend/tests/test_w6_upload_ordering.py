"""W6 rows 3 and 3b: authorization before ingestion, and the refusal precedence.

Row 3 is the ordering proof: an oversized body from a caller who may not write answers
**401 / 403 / 404 / 404 and never 413**, with the body unread.

Row 3b is the refusal precedence of §5.4, split the way the rule itself is:

* **(a) Declared length** — a 25 MiB body sent with an honest `Content-Length` is 413
  `REQUEST_TOO_LARGE` refused *before any body byte and before any part header*.
* **(b) First observed wins**, driven chunked with no `Content-Length` — the same body
  answers a *different* code per declared type, which is the whole point.
* **(c) Every case also asserts the refusal stopped the read**: the response carries
  `Connection: close` and the test's own body generator records how many bytes the route
  actually pulled. A case that drained the remainder, or read materially past the
  refusal point, fails.

**How the byte accounting works, and why `Request.stream` is patched.** Starlette's
`TestClient` hands the whole request body to the app in **one** `http.request` message —
it does not reproduce an ASGI server's chunking — so an unpatched client cannot show an
incremental refusal at all: every arm would read 25 MiB and answer `REQUEST_TOO_LARGE`,
which would silently "pass" for the wrong reason. The fixture below therefore replaces
`Request.stream` with a lazily-generated chunk sequence (the same technique the W5
mid-upload race regressions use) and records exactly how many bytes the route pulled from
it. Nothing large crosses the harness: a 25 MiB arm that stops after 1 MiB never
generates the remaining 24 MiB, which *is* the no-drain property being asserted.
"""

from __future__ import annotations

import pytest
from starlette.requests import Request

from backend.app import document_storage as storage
from backend.app.platform.delivery.errors import DeliveryError
from backend.app.platform.documents import limits
from backend.app.platform.documents import multipart as multipart_mod
from backend.tests._w4_helpers import (  # noqa: PLC0414 -- pytest fixture exports
    PREFIX,
    add_member,
    env as env,
    envelope,
    make_project,
    user_id,
)
from backend.tests.conftest import cookie_login
from backend.tests.test_w6_documents_api import BOUNDARY, multipart, upload_headers

TEXT_CAP = storage.MAX_INPUT_BYTES["text/plain"]
PDF_CAP = storage.MAX_INPUT_BYTES["application/pdf"]
ENVELOPE_CAP = limits.REQUEST_MAX_BYTES
CHUNK = 64 * 1024


class LazyBody:
    """A multipart body produced on demand, recording what the route pulled.

    `prefix` is the framing up to and including the `file` part's blank line, `filler`
    is how many body bytes follow, and `suffix` closes the part and the envelope.
    Nothing is materialized: one 64 KiB block is reused and the generator stops the
    instant the route stops asking.
    """

    def __init__(self, prefix: bytes, filler: int, suffix: bytes) -> None:
        self.prefix = prefix
        self.filler = filler
        self.suffix = suffix
        self.sent = 0

    @property
    def declared_length(self) -> int:
        return len(self.prefix) + self.filler + len(self.suffix)

    async def chunks(self):
        """Async so a stalling subclass can `await asyncio.sleep` — a blocking sleep
        inside the body generator would pin the event loop and the total deadline could
        never fire, which would make the 408 arm pass for the wrong reason."""
        yield self.prefix
        remaining = self.filler
        block = b"\x20" * CHUNK
        while remaining > 0:
            size = min(CHUNK, remaining)
            remaining -= size
            yield block[:size] if size != CHUNK else block
        yield self.suffix


def body_for(
    *,
    media_type: str | None,
    filler: int,
    filename: str = "payload.bin",
    title: str | None = "Oversized",
    note: str | None = None,
    extra_fields: tuple[tuple[str, str], ...] = (),
) -> LazyBody:
    """One `LazyBody` whose `file` part carries `filler` bytes."""
    head, _ = multipart(
        b"",
        filename=filename,
        media_type=media_type,
        title=title,
        note=note,
        extra_fields=extra_fields,
        closing=False,
    )
    # `multipart(b"", closing=False)` ends with the empty part body plus its CRLF; strip
    # that CRLF so the filler sits exactly where the part body begins.
    assert head.endswith(b"\r\n")
    return LazyBody(head[:-2], filler, b"\r\n" + f"--{BOUNDARY}--\r\n".encode())


@pytest.fixture
def streamed(monkeypatch):
    """Replace `Request.stream` with the test's own lazy chunk sequence.

    Returns a one-key holder the test fills with the `LazyBody` it wants the route to
    read; `body.sent` afterwards is exactly how many bytes the route pulled.
    """
    holder: dict[str, LazyBody] = {}
    real_stream = Request.stream

    async def stream(self):
        body = holder.get("body")
        if body is None:
            # Every other request in the test — the cookie login's JSON body, for one —
            # must still read its real body, or the patch would break the fixture setup
            # rather than the route under test.
            async for chunk in real_stream(self):
                yield chunk
            return
        async for chunk in body.chunks():
            body.sent += len(chunk)
            yield chunk

    monkeypatch.setattr(Request, "stream", stream)
    return holder


@pytest.fixture
def parser_spy(monkeypatch):
    """Counts bytes fed to the scanner and part headers it parsed.

    Both are zero when the declared-length gate refuses, because the gate runs before the
    scanner is constructed — which is the ordering row 3b(a) is about.
    """
    counters = {"fed": 0, "headers": 0}
    real_feed = multipart_mod.MultipartScanner.feed
    real_begin = multipart_mod.MultipartScanner._begin_part

    def feed(self, chunk):
        counters["fed"] += len(chunk)
        return real_feed(self, chunk)

    def begin(self, raw):
        counters["headers"] += 1
        return real_begin(self, raw)

    monkeypatch.setattr(multipart_mod.MultipartScanner, "feed", feed)
    monkeypatch.setattr(multipart_mod.MultipartScanner, "_begin_part", begin)
    return counters


@pytest.fixture
def upload_env(env):
    """A project where `admin` and `manager` may write and `manager2` is a plain member."""
    client, db, settings = env
    project = make_project(client, settings, "admin", slug="uploads")
    pid = project["id"]
    add_member(client, settings, pid, user_id(db, "manager"), kind="manager", key="uo1")
    add_member(client, settings, pid, user_id(db, "manager2"), kind="member", key="uo2")
    return client, db, settings, pid


def _send(
    client,
    settings,
    pid,
    streamed,
    body,
    *,
    actor="admin",
    key="ordering",
    declared=False,
    cookie=False,
    csrf=None,
    anonymous=False,
):
    """Issue the upload with `body` as the streamed request body.

    The request itself carries no payload — `Request.stream` is what the route reads —
    so `Content-Length` is set explicitly when the arm wants the declared-length gate and
    is absent otherwise, which is the "chunked, no declared length" half of the rule.
    """
    streamed["body"] = body
    sent = upload_headers(
        settings, actor, content_type=f"multipart/form-data; boundary={BOUNDARY}", key=key
    )
    if cookie or anonymous:
        sent.pop("Authorization", None)
    if csrf is not None:
        sent["X-CSRF-Token"] = csrf
    request = client.build_request("POST", f"{PREFIX}/{pid}/documents", headers=sent)
    if declared:
        request.headers["Content-Length"] = str(body.declared_length)
    return client.send(request)


def _assert_stopped(response, body, *, at_most: int):
    """(c): the read stopped, nothing was drained, and the connection is closed."""
    assert response.headers.get("Connection") == "close", dict(response.headers)
    assert body.sent <= at_most, f"read {body.sent} bytes, expected at most {at_most}"


# --------------------------------------------------------------------------- #
# Row 3 — authorization before ingestion
# --------------------------------------------------------------------------- #


def test_row3_an_oversized_body_from_an_unauthenticated_caller_is_401_unread(
    upload_env, streamed
):
    client, _db, settings, pid = upload_env
    body = body_for(media_type="application/pdf", filler=PDF_CAP + 1)
    response = _send(client, settings, pid, streamed, body, key="anon", anonymous=True)
    envelope(response, 401)
    assert body.sent == 0


def test_row3_an_oversized_body_without_csrf_is_403_unread(upload_env, streamed):
    client, _db, settings, pid = upload_env
    cookie_login(client, "admin")
    body = body_for(media_type="application/pdf", filler=PDF_CAP + 1)
    response = _send(client, settings, pid, streamed, body, key="nocsrf", cookie=True)
    envelope(response, 403)
    assert response.json()["error"]["message"] == "CSRF token missing or invalid"
    assert body.sent == 0


@pytest.mark.parametrize(
    ("actor", "why"),
    [("viewer", "the area denies a viewer every write"), ("manager2", "member object authority")],
)
def test_row3_an_oversized_body_from_a_caller_who_may_not_write_is_404_unread(
    upload_env, streamed, actor, why
):
    client, _db, settings, pid = upload_env
    body = body_for(media_type="application/pdf", filler=PDF_CAP + 1)
    response = _send(client, settings, pid, streamed, body, actor=actor, key=f"denied-{actor}")
    assert response.status_code == 404, (why, response.text)
    assert response.json()["error"]["code"] == "HTTP_ERROR"
    assert body.sent == 0, why


# --------------------------------------------------------------------------- #
# Row 3b (a) — the declared-length gate
# --------------------------------------------------------------------------- #


def test_row3b_a_declared_length_over_the_envelope_is_refused_before_any_byte(
    upload_env, streamed, parser_spy
):
    client, _db, settings, pid = upload_env
    body = body_for(media_type="application/pdf", filler=25 * 1024 * 1024)
    response = _send(client, settings, pid, streamed, body, key="declared", declared=True)
    refusal = envelope(response, 413, code="REQUEST_TOO_LARGE")
    assert refusal["error"]["details"] == {"request_max_bytes": ENVELOPE_CAP}
    assert body.sent == 0, "no body byte may be read"
    assert parser_spy == {"fed": 0, "headers": 0}, "no part header may be parsed"
    _assert_stopped(response, body, at_most=0)


def test_an_honest_declared_length_inside_the_envelope_is_not_refused(upload_env, streamed):
    """The gate refuses on a size the server has not seen, so it must not over-refuse."""
    client, _db, settings, pid = upload_env
    payload, _ = multipart(b"hello", filename="a.txt", media_type="text/plain", title="Small")
    body = LazyBody(payload, 0, b"")
    response = _send(client, settings, pid, streamed, body, key="small", declared=True)
    envelope(response, 201)


# --------------------------------------------------------------------------- #
# Row 3b (b) — first observed wins, chunked with no Content-Length
# --------------------------------------------------------------------------- #


def test_row3b_a_chunked_pdf_past_its_cap_is_document_too_large(upload_env, streamed, parser_spy):
    client, _db, settings, pid = upload_env
    body = body_for(media_type="application/pdf", filler=25 * 1024 * 1024)
    response = _send(client, settings, pid, streamed, body, key="chunked-pdf")
    refusal = envelope(response, 413, code="DOCUMENT_TOO_LARGE")
    assert refusal["error"]["details"] == {"max_bytes": PDF_CAP}
    assert parser_spy["headers"] == 2, "the title part, then the file part"
    # Stopped at cap + 1 part-body bytes, plus at most one chunk of slack and the framing.
    _assert_stopped(response, body, at_most=PDF_CAP + CHUNK + len(body.prefix) + 16)


def test_row3b_a_chunked_text_part_past_its_cap_is_document_too_large(upload_env, streamed):
    client, _db, settings, pid = upload_env
    body = body_for(media_type="text/plain", filler=25 * 1024 * 1024, filename="big.txt")
    response = _send(client, settings, pid, streamed, body, key="chunked-text")
    refusal = envelope(response, 413, code="DOCUMENT_TOO_LARGE")
    assert refusal["error"]["details"] == {"max_bytes": TEXT_CAP}
    # The same 25 MiB body, a different code *and* a far earlier stopping point: the
    # proof that the cap came from the part's own declared type.
    _assert_stopped(response, body, at_most=TEXT_CAP + CHUNK + len(body.prefix) + 16)


def test_row3b_an_unsupported_declared_type_is_415_at_the_part_header(
    upload_env, streamed, parser_spy
):
    client, _db, settings, pid = upload_env
    body = body_for(media_type="application/zip", filler=25 * 1024 * 1024, filename="payload.zip")
    response = _send(client, settings, pid, streamed, body, key="chunked-zip")
    refusal = envelope(response, 415, code="DOCUMENT_TYPE_UNSUPPORTED")
    assert refusal["error"]["details"] == {
        "allowed_media_types": sorted(storage.DECLARED_MEDIA_TYPES)
    }
    assert parser_spy["headers"] == 2, "title, then the file part whose type was refused"
    # Decided before one byte of the part body was consumed: fewer than 64 KiB were read.
    _assert_stopped(response, body, at_most=CHUNK)


def test_row3b_a_pdf_at_exactly_cap_plus_one_is_document_too_large_not_request_too_large(
    upload_env, streamed
):
    """The envelope total is still under its ceiling at that moment, so the per-type cap
    is the first limit observed."""
    client, _db, settings, pid = upload_env
    body = body_for(media_type="application/pdf", filler=PDF_CAP + 1)
    assert body.declared_length < ENVELOPE_CAP, "the envelope must not be reachable here"
    response = _send(client, settings, pid, streamed, body, key="exact-pdf")
    refusal = envelope(response, 413, code="DOCUMENT_TOO_LARGE")
    assert refusal["error"]["details"] == {"max_bytes": PDF_CAP}


def test_row3b_a_pdf_inside_its_cap_plus_framing_past_the_envelope_is_request_too_large(
    upload_env, streamed
):
    """No per-type cap was exceeded: the non-file bytes pushed the running total over."""
    client, _db, settings, pid = upload_env
    # The padding is **framing**, not part body: 80 KiB of RFC 2046 preamble, the bytes
    # before the first boundary, which a parser discards. Putting it in the `file` part
    # instead would breach the per-type cap and prove the opposite of this arm.
    prefix, _ = multipart(
        b"", filename="big.pdf", media_type="application/pdf", title="Envelope", closing=False
    )
    preamble = b"X" * (80 * 1024)
    assert BOUNDARY.encode() not in preamble
    body = LazyBody(
        preamble + prefix[:-2], PDF_CAP, b"\r\n" + f"--{BOUNDARY}--\r\n".encode()
    )
    assert body.declared_length > ENVELOPE_CAP
    response = _send(client, settings, pid, streamed, body, key="envelope-overflow")
    refusal = envelope(response, 413, code="REQUEST_TOO_LARGE")
    assert refusal["error"]["details"] == {"request_max_bytes": ENVELOPE_CAP}
    _assert_stopped(response, body, at_most=ENVELOPE_CAP + CHUNK)


def test_row3b_two_file_parts_are_multipart_invalid(upload_env):
    client, _db, settings, pid = upload_env
    payload, content_type = multipart(
        b"first",
        filename="a.txt",
        media_type="text/plain",
        title="Two files",
        extra_file=b"second",
    )
    response = client.post(
        f"{PREFIX}/{pid}/documents",
        content=payload,
        headers=upload_headers(settings, "admin", content_type=content_type, key="two-files"),
    )
    refusal = envelope(response, 422, code="MULTIPART_INVALID")
    assert refusal["error"]["details"]["errors"] == [
        {"loc": ["body", "file"], "msg": "this field was sent more than once", "type": "duplicate"}
    ]
    assert response.headers.get("Connection") == "close"


def test_row3b_a_repeated_text_part_and_an_unknown_field_are_multipart_invalid(upload_env):
    client, _db, settings, pid = upload_env
    repeated, content_type = multipart(
        b"x",
        filename="a.txt",
        media_type="text/plain",
        title="Repeat",
        note="first",
        repeat_note=True,
    )
    refusal = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=repeated,
            headers=upload_headers(settings, "admin", content_type=content_type, key="rep"),
        ),
        422,
        code="MULTIPART_INVALID",
    )
    assert refusal["error"]["details"]["errors"][0]["loc"] == ["body", "note"]

    unknown, content_type = multipart(
        b"x",
        filename="a.txt",
        media_type="text/plain",
        title="Unknown",
        extra_fields=(("project_id", "7"),),
    )
    refusal = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=unknown,
            headers=upload_headers(settings, "admin", content_type=content_type, key="unk"),
        ),
        422,
        code="MULTIPART_INVALID",
    )
    assert refusal["error"]["details"]["errors"] == [
        {
            "loc": ["body", "project_id"],
            "msg": "Extra inputs are not permitted",
            "type": "extra_forbidden",
        }
    ]


def test_a_title_part_on_the_revision_route_is_an_unknown_field(upload_env):
    """`PUT …/revisions` takes multipart **minus `title`**: renaming is not a revision."""
    client, _db, settings, pid = upload_env
    from backend.tests.test_w6_documents_api import create_document

    created, _ = create_document(client, settings, pid, key="titled")
    payload, content_type = multipart(
        b"next", filename="a.txt", media_type="text/plain", title="Renamed"
    )
    refusal = envelope(
        client.put(
            f"{PREFIX}/{pid}/documents/{created['document']['id']}/revisions",
            content=payload,
            headers=upload_headers(
                settings,
                "admin",
                content_type=content_type,
                key="rev-title",
                if_match=created["document"]["version"],
            ),
        ),
        422,
        code="MULTIPART_INVALID",
    )
    assert refusal["error"]["details"]["errors"][0]["loc"] == ["body", "title"]


def test_row3b_a_missing_file_part_and_a_malformed_envelope_are_multipart_invalid(upload_env):
    client, _db, settings, pid = upload_env
    only_text = (
        f"--{BOUNDARY}\r\n"
        'Content-Disposition: form-data; name="title"\r\n\r\n'
        f"No file\r\n--{BOUNDARY}--\r\n"
    ).encode()
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=only_text,
            headers=upload_headers(
                settings,
                "admin",
                content_type=f"multipart/form-data; boundary={BOUNDARY}",
                key="nofile",
            ),
        ),
        422,
        code="MULTIPART_INVALID",
    )
    truncated, content_type = multipart(
        b"x", filename="a.txt", media_type="text/plain", title="Truncated", closing=False
    )
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=truncated,
            headers=upload_headers(settings, "admin", content_type=content_type, key="trunc"),
        ),
        422,
        code="MULTIPART_INVALID",
    )
    envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=b"not multipart at all",
            headers=upload_headers(
                settings, "admin", content_type="application/json", key="notmultipart"
            ),
        ),
        422,
        code="MULTIPART_INVALID",
    )


def test_row3b_a_complete_in_cap_part_that_fails_validation_is_document_rejected(upload_env):
    """The last refusal in arrival order: content cannot be judged until the part is
    complete, which is why it comes after every size and type check."""
    client, _db, settings, pid = upload_env
    from backend.tests._w6_document_fixtures import invalid_utf8_text

    payload, content_type = multipart(
        invalid_utf8_text(), filename="broken.txt", media_type="text/plain", title="Broken"
    )
    refusal = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=payload,
            headers=upload_headers(settings, "admin", content_type=content_type, key="bad-utf8"),
        ),
        422,
        code="DOCUMENT_REJECTED",
    )
    assert refusal["error"]["details"]["reason"] == "TEXT_NOT_UTF8"


def test_an_over_long_title_is_a_pydantic_validation_error(upload_env):
    """§11 row 29: the §11 `title` limit is the model's, so it renders as
    `VALIDATION_ERROR` with `details.errors`, not as a multipart framing refusal."""
    client, _db, settings, pid = upload_env
    payload, content_type = multipart(
        b"x", filename="a.txt", media_type="text/plain", title="t" * 201
    )
    refusal = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=payload,
            headers=upload_headers(settings, "admin", content_type=content_type, key="longtitle"),
        ),
        422,
        code="VALIDATION_ERROR",
    )
    assert refusal["error"]["details"]["errors"][0]["loc"] == ["body", "title"]


def test_an_over_long_note_is_measured_in_bytes_not_characters(upload_env):
    """`note` is <= 2000 **bytes** of UTF-8 (§11), so 1001 two-byte characters is over."""
    client, _db, settings, pid = upload_env
    payload, content_type = multipart(
        b"x", filename="a.txt", media_type="text/plain", title="Note", note="é" * 1001
    )
    refusal = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=payload,
            headers=upload_headers(settings, "admin", content_type=content_type, key="longnote"),
        ),
        422,
        code="VALIDATION_ERROR",
    )
    assert refusal["error"]["details"]["errors"][0]["loc"] == ["body", "note"]


# --------------------------------------------------------------------------- #
# The read deadline (§11 row 10)
# --------------------------------------------------------------------------- #


def test_a_body_that_never_finishes_arriving_is_408(upload_env, streamed, monkeypatch):
    """Read at call time, so the deadline can be shortened instead of waited out."""
    client, _db, settings, pid = upload_env
    monkeypatch.setattr(limits, "UPLOAD_READ_DEADLINE_SECONDS", 0.05)

    class Stalling(LazyBody):
        async def chunks(self):
            import asyncio

            yield self.prefix
            await asyncio.sleep(0.5)
            yield self.suffix

    base = body_for(media_type="text/plain", filler=4)
    response = _send(
        client,
        settings,
        pid,
        streamed,
        Stalling(base.prefix, base.filler, base.suffix),
        key="slow",
    )
    refusal = envelope(response, 408, code="DOCUMENT_UPLOAD_TIMEOUT")
    assert refusal["error"]["details"] == {"max_seconds": 0.05}
    assert response.headers.get("Connection") == "close"


# --------------------------------------------------------------------------- #
# Round-2 I1 — the envelope ceiling is a byte position, not a per-chunk verdict
# --------------------------------------------------------------------------- #


class FixedChunks(LazyBody):
    """A fully materialized body replayed in fixed-size pieces.

    `LazyBody` always yields in 64 KiB blocks, which is exactly what hides a
    chunk-boundary bug: the point of these arms is to drive the *same* byte sequence at
    chunk sizes 1, an odd number and one piece, and get the same answer every time.
    """

    def __init__(self, payload: bytes, chunk_size: int) -> None:
        super().__init__(payload, 0, b"")
        self.payload = payload
        self.chunk_size = chunk_size

    @property
    def declared_length(self) -> int:
        return len(self.payload)

    async def chunks(self):
        for offset in range(0, len(self.payload), self.chunk_size):
            yield self.payload[offset : offset + self.chunk_size]


def _crossing_frame(*, preamble: int = 0) -> tuple[bytes, bytes]:
    """The framing **before** the `file` part's body, and the framing after it.

    Split rather than returned whole because the two limits are measured from different
    places: the per-type cap counts from the first body byte, so the envelope ceiling has
    to be expressed relative to `len(before)` and **never** include the closing framing
    (r3 I1 — the earlier arithmetic charged the 23 closing bytes to the body, which put
    the part's crossing byte four bytes *ahead* of the envelope's in the arm that claimed
    the opposite).

    The RFC 2046 preamble — everything before the first delimiter — is discarded by the
    parser but **counted** toward the envelope total, so it is the one knob that moves
    the envelope's crossing byte relative to the part body's, without touching either
    limit.
    """
    head, _ = multipart(
        b"", filename="payload.bin", media_type="text/plain", title=None, closing=False
    )
    # `multipart(b"", closing=False)` ends with the empty body plus its CRLF; dropping
    # that CRLF leaves the framing that ends exactly where the body begins.
    assert head.endswith(b"\r\n")
    return b"P" * preamble + head[:-2], b"\r\n" + f"--{BOUNDARY}--\r\n".encode()


def _crossing_body(*, preamble: int, filler: int) -> bytes:
    """One envelope whose `file` part carries `filler` bytes behind `preamble` junk."""
    before, after = _crossing_frame(preamble=preamble)
    return before + b"\x20" * filler + after


#: The `text/plain` cap both I1 arms run under. Small enough that a one-byte-at-a-time
#: arm is instant; the arithmetic is the 20 MiB / 21037056 pair's, scaled down.
TINY_CAP = 100

#: The delimiter the parser matches on, and the chunk sizes every I1 arm is driven at.
#: `len(needle) ± 1` is in the list because the old parser withheld exactly `len(needle)`
#: bytes: a chunk that straddles that length is where a fixed-tail bug shows.
_NEEDLE_BYTES = len(b"\r\n--" + BOUNDARY.encode())
CHUNK_SIZES = (1, 7, _NEEDLE_BYTES - 1, _NEEDLE_BYTES + 1, 10_000)
CHUNK_IDS = ("one", "odd", "needle-1", "needle+1", "whole")


def _tiny_caps(monkeypatch, *, slack: int) -> tuple[int, int]:
    """Shrink the `text/plain` cap and place the envelope ceiling `slack` bytes past it.

    Both numbers are read at call time — `storage.MAX_INPUT_BYTES` in `_begin_part`,
    `limits.REQUEST_MAX_BYTES` in `feed` — so this moves the two crossing points relative
    to each other without touching the parser.

    **The ceiling is measured from the first body byte**, so `slack` *is* the distance
    between the two crossing points: the part's refusal fires on body byte `cap + 1`,
    i.e. request byte `len(before) + cap + 1`, and the envelope's on request byte
    `len(before) + cap + slack + 1`. So `slack <= 0` means the envelope's byte comes
    first (at `slack == 0` they fall on the same byte, and `feed` hands the parser only
    the bytes at or below the ceiling, so the part never sees its crossing byte) and
    `slack >= 1` means the part's does. Both arms below drive the boundary case.
    """
    monkeypatch.setitem(storage.MAX_INPUT_BYTES, "text/plain", TINY_CAP)
    before, _after = _crossing_frame()
    envelope_cap = len(before) + TINY_CAP + slack
    monkeypatch.setattr(limits, "REQUEST_MAX_BYTES", envelope_cap)
    return TINY_CAP, envelope_cap


@pytest.mark.parametrize("chunk_size", CHUNK_SIZES, ids=CHUNK_IDS)
@pytest.mark.parametrize("slack", [-20, -1, 0], ids=["far", "one", "tie"])
def test_i1_the_envelope_wins_when_its_byte_comes_first_whatever_the_chunking(
    upload_env, streamed, monkeypatch, chunk_size, slack
):
    """The envelope's refused byte is at or before the part's, so the answer is
    `REQUEST_TOO_LARGE` — **and stays it** at every chunk size, one byte at a time
    included.

    Before the round-2 fix, `feed` drained an entire chunk before judging the envelope,
    so a single large chunk let the later per-type refusal overtake the earlier envelope
    overflow. `slack = -1` and `slack = 0` are the crossing point itself: one byte either
    way flips the expected code, which is what makes the pair an ordering test rather than
    a restatement of whichever code the parser happens to produce.
    """
    client, _db, settings, pid = upload_env
    cap, envelope_cap = _tiny_caps(monkeypatch, slack=slack)
    payload = _crossing_body(preamble=0, filler=cap + 100)
    body = FixedChunks(payload, chunk_size)
    response = _send(client, settings, pid, streamed, body, key=f"i1-env-{slack}-{chunk_size}")
    refusal = envelope(response, 413, code="REQUEST_TOO_LARGE")
    assert refusal["error"]["details"] == {"request_max_bytes": envelope_cap}
    assert response.headers.get("Connection") == "close"


@pytest.mark.parametrize("chunk_size", CHUNK_SIZES, ids=CHUNK_IDS)
@pytest.mark.parametrize("slack", [1, 40], ids=["one", "far"])
def test_i1_the_per_type_cap_still_wins_when_its_byte_comes_first(
    upload_env, streamed, monkeypatch, chunk_size, slack
):
    """The mirror arm, so the fix cannot be "always prefer the envelope": here the
    envelope sits past the part cap, so the part's own `cap + 1` byte arrives first and
    the answer is `DOCUMENT_TOO_LARGE`, again at every chunk size.

    `slack = 1` is the regression: a parser that withholds a fixed `len(needle)` tail
    charges the part 21 bytes late, so **it answers `REQUEST_TOO_LARGE` here** — the
    envelope byte it had not yet reached when the part cap was already crossed.
    """
    client, _db, settings, pid = upload_env
    cap, _envelope_cap = _tiny_caps(monkeypatch, slack=slack)
    payload = _crossing_body(preamble=0, filler=cap + 100)
    body = FixedChunks(payload, chunk_size)
    response = _send(client, settings, pid, streamed, body, key=f"i1-cap-{slack}-{chunk_size}")
    refusal = envelope(response, 413, code="DOCUMENT_TOO_LARGE")
    assert refusal["error"]["details"] == {"max_bytes": cap}
    assert response.headers.get("Connection") == "close"


# --------------------------------------------------------------------------- #
# Round-3 I1/I2 — the scanner itself, at every chunk size, with no route in the way
# --------------------------------------------------------------------------- #


def _scan(payload: bytes, chunk_size: int, *, allow_title: bool = True) -> str | None:
    """Feed one byte sequence to a fresh scanner and return the refusal code, or `None`.

    Driven straight at `MultipartScanner` rather than through the route: the property
    under test is a property of the parser (the same bytes produce the same refusal at
    every chunk size), and a route-level arm also pays for authorization, a project and a
    database on every one of them.
    """
    scanner = multipart_mod.MultipartScanner(BOUNDARY.encode(), allow_title=allow_title)
    try:
        for offset in range(0, len(payload), chunk_size):
            scanner.feed(payload[offset : offset + chunk_size])
        scanner.finish()
    except DeliveryError as exc:
        return exc.code
    return None


def test_i1_the_part_cap_fires_on_the_byte_that_crosses_it(monkeypatch):
    """**The regression for "do not withhold bytes already identifiable as content".**

    Fed one byte at a time, the refusal must land on body byte `cap + 1` — not `cap + 1 +
    len(needle)`, which is where a parser holding a fixed delimiter-length tail back
    charges it. The spaces in this body can never begin `\\r\\n--boundary`, so every one
    of them is identifiable as content the moment it arrives.
    """
    monkeypatch.setitem(storage.MAX_INPUT_BYTES, "text/plain", TINY_CAP)
    before, after = _crossing_frame()
    payload = before + b"\x20" * (TINY_CAP + 60) + after
    scanner = multipart_mod.MultipartScanner(BOUNDARY.encode(), allow_title=True)

    fed = 0
    with pytest.raises(DeliveryError) as refusal:
        for index in range(len(payload)):
            # Counted *before* the call, so the byte the refusal was raised on is
            # included: it is the one the assertion below is about.
            fed += 1
            scanner.feed(payload[index : index + 1])
    assert refusal.value.code == "DOCUMENT_TOO_LARGE"
    assert refusal.value.details == {"max_bytes": TINY_CAP}
    assert fed == len(before) + TINY_CAP + 1, (
        f"refused after {fed - len(before)} body bytes, expected {TINY_CAP + 1}"
    )


@pytest.mark.parametrize(
    ("what", "slack", "expected"),
    [
        ("envelope first", -1, "REQUEST_TOO_LARGE"),
        ("same byte", 0, "REQUEST_TOO_LARGE"),
        ("part cap first", 1, "DOCUMENT_TOO_LARGE"),
        ("part cap well first", 40, "DOCUMENT_TOO_LARGE"),
    ],
)
def test_i1_the_refusal_is_identical_at_every_chunk_size(monkeypatch, what, slack, expected):
    """§5.4's chunk-invariance, stated as the property it is: one byte sequence, five
    chunk sizes — 1, an odd number, `len(needle) ± 1` and the whole body — and **one**
    refusal code. A parser whose withheld tail is a fixed length answers differently at
    the sizes that straddle it."""
    cap, _envelope_cap = _tiny_caps(monkeypatch, slack=slack)
    payload = _crossing_body(preamble=0, filler=cap + 100)
    answers = {size: _scan(payload, size) for size in CHUNK_SIZES}
    assert set(answers.values()) == {expected}, (what, answers)


def test_i1_a_body_ending_in_a_delimiter_prefix_is_still_charged_once_it_is_content():
    """The other half of "minimal": a trailing run that *could* still be the delimiter is
    legitimately withheld, and is charged the instant the next byte says it is not.

    Four tails — none, `\\r`, `\\r\\n`, `\\r\\n--` — each followed by the one byte that
    crosses the cap. The cap is set so that the crossing byte is the last one, so a
    parser that withheld too much would never charge it at all and the body would be
    accepted.
    """
    before, after = _crossing_frame()
    for tail in (b"", b"\r", b"\r\n", b"\r\n--"):
        payload = before + b"\x20" * 8 + tail + b"\x20" + after
        # Exactly one byte under what this body carries before its closing delimiter.
        cap = 8 + len(tail)
        for size in CHUNK_SIZES:
            scanner = multipart_mod.MultipartScanner(BOUNDARY.encode(), allow_title=True)
            original = dict(storage.MAX_INPUT_BYTES)
            storage.MAX_INPUT_BYTES["text/plain"] = cap
            try:
                refusal = None
                try:
                    for offset in range(0, len(payload), size):
                        scanner.feed(payload[offset : offset + size])
                    scanner.finish()
                except DeliveryError as exc:
                    refusal = exc.code
            finally:
                storage.MAX_INPUT_BYTES.clear()
                storage.MAX_INPUT_BYTES.update(original)
            assert refusal == "DOCUMENT_TOO_LARGE", (tail, size, refusal)


# --------------------------------------------------------------------------- #
# Round-3 I2 — `MAX_PART_HEADER_BYTES` binds a complete header too
# --------------------------------------------------------------------------- #

#: The bound both I2 arms run under, so the payloads stay a few hundred bytes. Read at
#: call time in `_drain`, exactly as the two size caps are.
HEADER_BOUND = 200


def _headered_body(header_bytes: int, *, media_type: str = "text/plain") -> bytes:
    """One envelope whose `file` part header block is **exactly** `header_bytes` long.

    "The header block" is what the parser measures: every header line joined by CRLF,
    *without* the trailing CRLF that belongs to the `\\r\\n\\r\\n` terminator. The padding
    rides on an extra header rather than on the filename, so the length is a property of
    the block and not of §4.4's filename rules.
    """
    lines = [
        'Content-Disposition: form-data; name="file"; filename="payload.bin"',
        f"Content-Type: {media_type}",
        "X-Pad: ",
    ]
    raw = "\r\n".join(lines)
    padding = header_bytes - len(raw)
    assert padding >= 0, f"{header_bytes} is shorter than the minimum header block"
    raw += "p" * padding
    assert len(raw) == header_bytes
    return (
        f"--{BOUNDARY}\r\n".encode()
        + raw.encode()
        + b"\r\n\r\n"
        + b"body"
        + b"\r\n"
        + f"--{BOUNDARY}--\r\n".encode()
    )


def test_i2_an_over_long_part_header_is_refused_whole_as_well_as_split(monkeypatch):
    """**The I2 regression.** The bound used to be checked only while the terminator was
    still absent, so a header delivered **complete** walked straight past it while the
    identical header split across two reads was refused — a result that depended on the
    client's chunking, which §5.4 forbids outright. One byte over the bound is
    `MULTIPART_INVALID` at every chunk size, the whole body included."""
    monkeypatch.setattr(limits, "MAX_PART_HEADER_BYTES", HEADER_BOUND)
    payload = _headered_body(HEADER_BOUND + 1)
    answers = {size: _scan(payload, size) for size in CHUNK_SIZES}
    assert set(answers.values()) == {"MULTIPART_INVALID"}, answers


def test_i2_a_part_header_at_the_bound_is_accepted_at_every_chunk_size(monkeypatch):
    """The other direction, and the other half of the same chunk-dependence: a header of
    exactly `MAX_PART_HEADER_BYTES` is inside the bound, so it must be **accepted** — and
    it used to be refused when fed one byte at a time, because the incomplete-header
    check counted the terminator's own bytes against the header's bound."""
    monkeypatch.setattr(limits, "MAX_PART_HEADER_BYTES", HEADER_BOUND)
    payload = _headered_body(HEADER_BOUND)
    answers = {size: _scan(payload, size) for size in CHUNK_SIZES}
    assert set(answers.values()) == {None}, answers


def test_i2_the_route_answers_the_framing_422_for_a_complete_over_long_header(
    upload_env, monkeypatch
):
    """The same refusal through the route, since `TestClient` hands the whole body over
    in one message — which is precisely the path that bypassed the bound."""
    client, _db, settings, pid = upload_env
    monkeypatch.setattr(limits, "MAX_PART_HEADER_BYTES", HEADER_BOUND)
    response = client.post(
        f"{PREFIX}/{pid}/documents",
        content=_headered_body(HEADER_BOUND + 1),
        headers=upload_headers(
            settings,
            "admin",
            content_type=f"multipart/form-data; boundary={BOUNDARY}",
            key="i2-complete",
        ),
    )
    refusal = envelope(response, 422, code="MULTIPART_INVALID")
    assert refusal["error"]["details"]["errors"] == [
        {
            "loc": ["body", "file"],
            "msg": "a multipart part header is too long",
            "type": "multipart.framing",
        }
    ]
    assert response.headers.get("Connection") == "close"


# --------------------------------------------------------------------------- #
# Round-2 M1 — `title` and `note` are capped as they stream, with the model's own code
# --------------------------------------------------------------------------- #


def test_m1_an_over_long_note_is_refused_before_the_file_body_is_read(
    upload_env, streamed
):
    """§5.4 step 4: a `note` past its 2000-byte §11 bound cannot satisfy the model, so it
    is refused **on the byte that crosses it** rather than after a 20 MiB PDF has been
    read — and with the same `VALIDATION_ERROR` the model answers, not a framing code."""
    client, _db, settings, pid = upload_env
    head, _ = multipart(
        b"",
        filename="payload.bin",
        media_type="application/pdf",
        title="Long note",
        note="n" * (limits.MAX_NOTE_BYTES + 1),
        closing=False,
    )
    assert head.endswith(b"\r\n")
    body = LazyBody(head[:-2], PDF_CAP, b"\r\n" + f"--{BOUNDARY}--\r\n".encode())
    response = _send(client, settings, pid, streamed, body, key="m1-note")
    refusal = envelope(response, 422, code="VALIDATION_ERROR")
    assert refusal["error"]["details"]["errors"] == [
        {
            "type": "value_error",
            "loc": ["body", "note"],
            "msg": f"Value error, must be at most {limits.MAX_NOTE_BYTES} bytes of UTF-8",
        }
    ]
    assert response.headers.get("Connection") == "close"
    # The file part never started: the whole refusal happened inside the `note` part.
    _assert_stopped(response, body, at_most=len(head) + CHUNK)


def test_m1_an_over_long_title_is_refused_while_streaming_with_the_models_code(
    upload_env, streamed
):
    """A `title` cannot be 200 characters once it is past 800 bytes, so the streaming
    bound refuses it with the identical `string_too_long` the model would."""
    client, _db, settings, pid = upload_env
    head, _ = multipart(
        b"",
        filename="payload.bin",
        media_type="application/pdf",
        title="t" * (limits.MAX_TITLE_PART_BYTES + 1),
        closing=False,
    )
    assert head.endswith(b"\r\n")
    body = LazyBody(head[:-2], PDF_CAP, b"\r\n" + f"--{BOUNDARY}--\r\n".encode())
    response = _send(client, settings, pid, streamed, body, key="m1-title")
    refusal = envelope(response, 422, code="VALIDATION_ERROR")
    assert refusal["error"]["details"]["errors"] == [
        {
            "type": "string_too_long",
            "loc": ["body", "title"],
            "msg": f"String should have at most {limits.MAX_TITLE_LENGTH} characters",
        }
    ]
    assert response.headers.get("Connection") == "close"


def test_m1_a_title_inside_the_streaming_bound_is_still_refused_by_the_model(upload_env):
    """201 characters is under the 800-byte streaming bound, so the *model* refuses it —
    and the two refusals are indistinguishable, which is the point of M1."""
    client, _db, settings, pid = upload_env
    payload, content_type = multipart(
        b"x", filename="a.txt", media_type="text/plain", title="t" * 201
    )
    refusal = envelope(
        client.post(
            f"{PREFIX}/{pid}/documents",
            content=payload,
            headers=upload_headers(settings, "admin", content_type=content_type, key="m1-model"),
        ),
        422,
        code="VALIDATION_ERROR",
    )
    assert refusal["error"]["details"]["errors"][0]["type"] == "string_too_long"
    assert refusal["error"]["details"]["errors"][0]["loc"] == ["body", "title"]
